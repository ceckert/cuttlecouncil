"""Owner decisions and untrusted repair hints. No model, GitHub or source reads."""

import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

HEX = re.compile(r"[a-f0-9]{64}")
SHA = re.compile(r"[a-f0-9]{40}")
TRUSTED_SOURCES = ("owner", "verified_repro")
LABELS = {
    "finding": ("confirmed", "incorrect", "duplicate", "deferred", "unknown"),
    "audit": ("caught", "missed", "clean", "false-alert", "unknown"),
}


def identities(jobs):
    """One decision per original observation, including a clean-pass audit slot."""
    for job in jobs:
        if job.get("status") not in ("posted", "clear", "findings"):
            continue
        for attempt in job.get("passes", []):
            if attempt.get("cached"):
                continue
            for row in [attempt, *attempt.get("observations", [])]:
                key = row.get("id")
                if isinstance(key, str) and HEX.fullmatch(key):
                    yield key, (
                        "audit" if row is attempt else "finding"
                    ), job, attempt, row


def records(root):
    for path in sorted(
        (root / "jobs").glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True
    ):
        yield json.loads(path.read_text())


def history(root):
    path = root / "judgments.json"
    if not path.exists():
        return []
    data = json.loads(path.read_text())
    if data.get("version") != 1 or not isinstance(data.get("events"), list):
        raise ValueError("unsupported judgment file")
    return data["events"]


def latest(events):
    return {e["id"]: e for e in events if e["source"] in TRUSTED_SOURCES}


def outcome(decisions, key, head):
    """Recheck older records written before proofs were bound to a reviewed head."""
    event = decisions.get(key)
    if not event:
        return "unknown"
    if event["source"] == "verified_repro":
        proof = event.get("proof") or {}
        if not (
            isinstance(proof, dict)
            and isinstance(head, str)
            and SHA.fullmatch(head)
            and proof.get("before_sha") == head
            and isinstance(proof.get("after_sha"), str)
            and SHA.fullmatch(proof["after_sha"])
            and proof["after_sha"] != head
            and isinstance(proof.get("command_sha256"), str)
            and HEX.fullmatch(proof["command_sha256"])
            and type(proof.get("before_exit")) is int
            and proof["before_exit"] != 0
            and type(proof.get("after_exit")) is int
            and proof["after_exit"] == 0
            and event["label"] in ("confirmed", "caught", "missed")
        ):
            return "unknown"
    return event["label"]


WORK_TYPES = frozenset(("bug", "feature", "maintenance", "tests"))
SIGNALS = WORK_TYPES | {"accepted", "redirected", "intentional", "reopened"}


def repair(root, key, data, repos, codes=()):
    """Accept two local runner attestations. Never execute the test or read its output."""
    signals = set(codes)
    if not signals <= SIGNALS or len(signals & WORK_TYPES) > 1:
        raise ValueError("expected known steering codes and at most one work type")
    if len(data) > 2048:
        raise ValueError("oversized repair proof")
    try:
        pair = json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("invalid repair proof") from None
    if not isinstance(pair, list) or len(pair) != 2:
        raise ValueError("expected a before/after result pair")
    for row in pair:
        if not (
            isinstance(row, dict)
            and row.keys() == {"sha", "exit", "command_sha256"}
            and type(row["exit"]) is int
            and isinstance(row["sha"], str)
            and isinstance(row["command_sha256"], str)
        ):
            raise ValueError("expected sha, integer exit and command_sha256 only")
    before, after = pair
    if not 0 < before["exit"] < 124 or after["exit"] != 0:
        raise ValueError("expected a test failure followed by a pass")
    if before["command_sha256"] != after["command_sha256"]:
        raise ValueError("test commands differ")
    event = record_repro(
        root, key, "confirmed", before["sha"], after["sha"],
        before["exit"], after["exit"], before["command_sha256"], repos=repos,
        signals=sorted(signals),
    )
    result = dict(label=event["label"], revision=event["revision"])
    if signals:
        result["signals"] = event.get("repair_signals", [])
    return result


def check_fix(directory, before, after):
    """Only local commit objects in the registered clone, including linked worktrees."""
    if not directory or not Path(directory).is_dir():
        raise ValueError("registered clone unavailable")
    env = dict(PATH=os.environ["PATH"], GIT_NO_LAZY_FETCH="1",
               GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")
    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=directory, env=env, timeout=10, stderr=subprocess.DEVNULL,
        ).strip()

    try:
        for sha in (before, after):
            if git("cat-file", "-t", sha) != b"commit":
                raise ValueError("expected commit objects")
        git("merge-base", "--is-ancestor", before, after)
        if git("rev-parse", before + "^{tree}") == git("rev-parse", after + "^{tree}"):
            raise ValueError("the fix must change the reviewed tree")
    except (OSError, subprocess.SubprocessError):
        raise ValueError("fix must descend from the reviewed commit in the registered clone") from None


def record_repro(
    root, key, label, before_sha, after_sha, before_exit, after_exit, command_sha256,
    *, repos=None, signals=None,
):
    """Record objective failing-before/passing-after proof. Never overrides an owner grade."""
    if not HEX.fullmatch(key):
        raise ValueError("expected a full local observation or audit ID")
    if not SHA.fullmatch(before_sha) or not SHA.fullmatch(after_sha):
        raise ValueError("expected 40-character lowercase hex commit SHAs")
    if before_sha == after_sha:
        raise ValueError("before_sha and after_sha must differ")
    if not HEX.fullmatch(command_sha256):
        raise ValueError("expected a 64-character lowercase hex command digest")
    b_exit, a_exit = int(before_exit), int(after_exit)
    if b_exit == 0 or a_exit != 0:
        raise ValueError("proof must fail before (nonzero) and pass after (0)")
    with (root / "judgments.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        target = next((t for t in identities(records(root)) if t[0] == key), None)
        if target is None:
            raise ValueError("unknown or reused observation")
        if before_sha != target[2].get("head"):
            raise ValueError("before_sha must match the reviewed head")
        kind = target[1]
        if label not in LABELS[kind] or label not in ("confirmed", "caught", "missed"):
            raise ValueError("invalid verified_repro label for " + kind)
        events = history(root)
        old = latest(events).get(key, {})
        if old.get("source") == "owner":
            raise ValueError("cannot override an explicit owner decision")
        event = dict(
            id=key,
            kind=kind,
            label=label,
            source="verified_repro",
            revision=len(events) + 1,
            time=int(time.time()),
            supersedes=old.get("revision"),
            proof=dict(
                before_sha=before_sha,
                after_sha=after_sha,
                before_exit=b_exit,
                after_exit=a_exit,
                command_sha256=command_sha256,
            ),
        )
        if repos is not None:
            inspect(root, key)
            check_fix(repos.get(target[2]["repo"]), before_sha, after_sha)
            # One atomic write. Context never enters the proof or decides the label.
            event["repair_signals"] = signals or []
        if old.get("proof") == event["proof"] and old.get("label") == label:
            return old
        if repos is not None and old:
            raise ValueError("different proof already recorded, review locally")
        events.append(event)
        with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as staging:
            json.dump(dict(version=1, events=events), staging)
            staging.flush()
            os.fsync(staging.fileno())
        Path(staging.name).replace(root / "judgments.json")
        return event


# Reviewer assessments are suggestions, never owner decisions or repair proofs.
REVIEW_REASONS = {
    "reproduced": "confirmed",
    "supported_path": "confirmed",
    "existing_guard": "incorrect",
    "contract_mismatch": "incorrect",
    "contradicted_by_test": "incorrect",
    "same_cause": "duplicate",
    "valid_deferred": "deferred",
    "state_unknown": "unknown",
    "inconclusive": "unknown",
    "priority_high": "unknown",
    "priority_low": "unknown",
}


def reviewer_feedback(root, repos, key, head, reason):
    if not SHA.fullmatch(head) or reason not in REVIEW_REASONS:
        raise ValueError("expected reviewed SHA and a supported reviewer reason")
    save(root, key, REVIEW_REASONS[reason], assessment=(repos, head, reason))
    return dict(recorded=reason, grade=False)


def save(root, key, label, *, revision=None, assessment=None):
    """No proposal can supersede a decision. Reject stale edits across UI and CLI."""
    if not HEX.fullmatch(key):
        raise ValueError("expected a full local observation or audit ID")
    with (root / "judgments.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        target = next((t for t in identities(records(root)) if t[0] == key), None)
        if target is None:
            raise ValueError("unknown or reused observation")
        kind = target[1]
        if label not in LABELS[kind]:
            raise ValueError("invalid label for " + kind)
        events = history(root)
        trusted = revision is not None
        old = latest(events).get(key, {})
        if assessment is not None:
            repos, head, reason = assessment
            _, _, job, run, _ = target
            if (
                trusted
                or old
                or kind != "finding"
                or job.get("kind") != "review"
                or job.get("head") != head
                or job.get("repo") not in repos
                or run.get("verified") is not True
                or run.get("cached") is not False
                or REVIEW_REASONS.get(reason) != label
            ):
                raise ValueError(
                    "expected an ungraded verified finding at the reviewed revision"
                )
            inspect(root, key)
            existing = next(
                (
                    e
                    for e in reversed(events)
                    if e["id"] == key and e.get("review_reason")
                ),
                None,
            )
            if existing:
                if existing["review_reason"] == reason:
                    return existing
                raise ValueError("reviewer feedback already recorded")
        if trusted and str(old.get("revision", 0)) != revision:
            raise ValueError("decision changed, refresh the inbox")
        if (
            not trusted
            and assessment is None
            and any(
                e["id"] == key and e["source"] == "suggestion" and e["label"] == label
                for e in events
            )
        ):
            return dict(status="already suggested")
        event = dict(
            id=key,
            kind=kind,
            label=label,
            source="owner" if trusted else "suggestion",
            revision=len(events) + 1,
            time=int(time.time()),
            supersedes=old.get("revision") if trusted else None,
        )
        if assessment is not None:
            event["review_reason"] = reason
            event["review_head"] = head
        events.append(event)
        with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as staging:
            json.dump(dict(version=1, events=events), staging)
            staging.flush()
            os.fsync(staging.fileno())
        Path(staging.name).replace(root / "judgments.json")
        return event


def inbox(jobs, events, limit=40, *, automatic=None):
    """Never expose raw finding text. Later activity is only an invitation to inspect."""
    accepted = (automatic or {}) | latest(events)
    hints = {e["id"]: e for e in events if e["source"] == "suggestion"}
    rows, seen, revisions = [], set(), {}
    # Per-PR timeline for candidate follow-up evidence. No inference of causality.
    for job in sorted(jobs, key=lambda j: j.get("updated", 0), reverse=True):
        family = (job.get("repo"), job.get("number"))
        head = job.get("head")
        if job.get("status") in ("posted", "clear", "findings"):
            revisions.setdefault(family, head)
        for key, kind, _, attempt, row in identities([job]):
            if key in seen:
                continue
            seen.add(key)
            grade = accepted.get(key, {})
            rows.append(
                dict(
                    id=key,
                    kind=kind,
                    role=attempt["role"],
                    chunk=attempt["chunk"],
                    number=job["number"],
                    repo=job["repo"],
                    head=head,
                    severity=row.get("severity"),
                    evidence=row.get("evidence"),
                    label=outcome(accepted, key, head),
                    revision=grade.get("revision", 0),
                    automatic=grade.get("source") == "automatic",
                    suggestion=hints.get(key, {}).get("label"),
                    review_reason=hints.get(key, {}).get("review_reason"),
                    followup=revisions[family] != head,
                )
            )
    rows.sort(
        key=lambda r: (bool(r["revision"]), not r["suggestion"], r["kind"] == "audit")
    )
    return rows[:limit] if limit is not None else rows


def inspect(root, key):
    """Retrieve the original claim locally, only if cache lineage still matches."""
    if not HEX.fullmatch(key):
        raise ValueError("invalid observation ID")
    for identity, kind, _, attempt, row in identities(records(root)):
        if identity != key or kind != "finding":
            continue
        digest = attempt.get("digest")
        if not isinstance(digest, str) or not HEX.fullmatch(digest):
            break
        path = root / (digest + ".review.json")
        if not path.is_file() or path.is_symlink():
            break
        answer = json.loads(path.read_text())
        idx = row.get("index")
        if (
            answer.get("attempt_id") != attempt["id"]
            or type(idx) is not int
            or not 0 <= idx < len(answer.get("findings", []))
        ):
            break
        claim = answer["findings"][idx]
        claimed = hashlib.sha256(
            json.dumps([attempt["id"], idx, claim], sort_keys=True).encode()
        ).hexdigest()
        if claimed != key:
            break
        return {name: claim[name] for name in ("path", "line", "severity", "detail")}
    raise ValueError("original claim unavailable or changed")


def pass_evidence(root, key, reveal):
    """Inspect scope first. A missing answer cannot count as silence."""
    if not HEX.fullmatch(key):
        raise ValueError("invalid ID")
    for identity, kind, job, run, _ in identities(records(root)):
        if identity != key:
            continue
        if not reveal:
            return pass_scope(job, run)
        if kind == "audit":
            return original_answer(root, run)
        break
    raise ValueError("original pass unavailable or changed")


def pass_scope(job, run):
    scope = job.get("scope") or {}
    return dict(
        repo=job["repo"],
        number=job["number"],
        head=job["head"],
        merge_base=job.get("merge_base"),
        role=run["role"],
        chunk=run["chunk"],
        chunks=job.get("chunks"),
        mode=scope.get("mode"),
        baseline=scope.get("baseline"),
        context=run.get("context"),
    )


def original_answer(root, run, *, require_verified=False):
    key = run["id"]
    digest = run.get("digest")
    if not isinstance(digest, str) or not HEX.fullmatch(digest):
        raise ValueError("original pass unavailable or changed")
    path = root / (digest + ".review.json")
    if path.is_symlink() or not path.is_file():
        raise ValueError("original pass unavailable or changed")
    answer = json.loads(path.read_text())
    if not isinstance(answer, dict):
        raise ValueError("original pass unavailable or changed")
    if require_verified and (
        run.get("verified") is not True
        or run.get("cached") is not False
        or answer.get("evidence_checked") is not True
        or answer.get("provider") != run["provider"]
    ):
        raise ValueError("original evidence unavailable or changed")
    claims = answer.get("findings")
    rows = run.get("observations")
    if (
        answer.get("attempt_id") != key
        or not isinstance(claims, list)
        or not isinstance(rows, list)
        or len(claims) != len(rows)
    ):
        raise ValueError("original pass unavailable or changed")
    for i, (claim, row) in enumerate(zip(claims, rows)):
        expected = hashlib.sha256(
            json.dumps([key, i, claim], sort_keys=True).encode()
        ).hexdigest()
        if (
            not isinstance(claim, dict)
            or not isinstance(row, dict)
            or type(row.get("index")) is not int
            or row["index"] != i
            or row.get("id") != expected
        ):
            raise ValueError("original pass changed")
    return [
        {k: claim[k] for k in ("path", "line", "severity", "detail")}
        for claim in claims
    ]


def projected_inbox(root, jobs):
    import autogrades

    jobs, events = list(jobs), history(root)
    return inbox(jobs, events, limit=None, automatic=autogrades.project(root, jobs, events))


def command(root, args):
    if len(args) == 2 and args[0] in ("context", "reveal"):
        return pass_evidence(root, args[1], args[0] == "reveal")
    if len(args) == 2 and args[0] == "inspect":
        return inspect(root, args[1])
    if not args or args == ["list"]:
        return projected_inbox(root, records(root))
    if len(args) == 4 and args[0] == "list" and args[2].isdigit() and SHA.fullmatch(args[3]):
        repo, number, head = args[1], int(args[2]), args[3]
        family = (
            job for job in records(root)
            if job.get("repo") == repo and job.get("number") == number
        )
        return [row for row in projected_inbox(root, family) if row["head"] == head]
    if len(args) == 2 and args[0] == "history" and HEX.fullmatch(args[1]):
        return [e for e in history(root) if e["id"] == args[1]]
    if len(args) == 3 and args[0] == "suggest":
        return save(root, args[1], args[2])
    if len(args) == 5 and args[0] == "grade" and args[4] == "confirm":
        return save(root, args[1], args[2], revision=args[3])
    if len(args) == 8 and args[0] == "record-repro":
        return record_repro(root, *args[1:])
    raise ValueError(
        "feedback list [REPO NUMBER HEAD] | inspect ID | context ID | reveal PASS_ID | history ID | repair ID [CODE ...] < proof.json | signal REPO NUMBER HEAD CODE | trends | severity | review ID BEFORE_SHA REASON | suggest ID LABEL | grade ID LABEL REVISION confirm | record-repro ID LABEL BEFORE_SHA AFTER_SHA BEFORE_EXIT AFTER_EXIT COMMAND_SHA256"
    )
