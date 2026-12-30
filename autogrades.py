"""Local, derived pass measurements. Never write judgments or train on them."""

from collections import Counter, defaultdict
import json
import re
import subprocess
import time

import audits
import evaluation
import families
import judgments as j

FILE = "automatic-audits.json"
WEEK = 7 * 86400
ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError)


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate JSON field")
    return dict(pairs)


def pin_contract(repo, base, head):
    """Prove only that a two-file update keeps a JSON pin equal to its gitlink."""
    import review

    def git(*args):
        return subprocess.check_output(
            ["git", "--no-replace-objects", *args],
            cwd=repo,
            timeout=1,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            env=dict(
                review.environment(),
                GIT_OPTIONAL_LOCKS="0",
                GIT_NO_LAZY_FETCH="1",
                GIT_ALLOW_PROTOCOL="",
                GIT_TERMINAL_PROMPT="0",
            ),
        )

    raw = git(
        "diff-tree",
        "--raw",
        "-r",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--no-commit-id",
        "--no-abbrev",
        "-z",
        base,
        head,
    )
    fields = raw.decode().split("\0")
    if len(fields) != 5:
        return None
    changes = {}
    for header, path in zip(fields[0:4:2], fields[1:4:2]):
        match = re.fullmatch(
            r":(100644|160000) \1 ([a-f0-9]{40}) ([a-f0-9]{40}) M", header
        )
        if not match:
            return None
        changes[match[1]] = (path, match[2], match[3])
    if len(changes) != 2:
        return None
    name, old, new = changes["160000"]
    path, before, after = changes["100644"]
    if not re.fullmatch("[a-zA-Z][a-zA-Z0-9_]{0,63}", name) or not path.endswith(
        ".json"
    ):
        return None
    key = name + "Sha"
    rest = []
    for blob, link in ((before, old), (after, new)):
        if int(git("cat-file", "-s", blob)) > 65536:
            return None
        content = git("cat-file", "blob", blob).decode()
        obj = json.loads(content, object_pairs_hook=unique)
        if not isinstance(obj, dict) or obj.pop(key, None) != link:
            return None
        rest.append(json.dumps(obj, sort_keys=True, allow_nan=False))
    if rest[0] == rest[1]:
        # Cache only digests of the exact refuted claims, never project paths.
        return [
            audits.fingerprint([path, f"{key} {phrase} the {name} gitlink{end}"])
            for phrase in ("does not match", "differs from")
            for end in ("", ".")
        ]


def control(contract, claims):
    if not claims:
        return "clean"
    if (
        len(claims) == 1
        and audits.fingerprint([claims[0]["path"], claims[0]["detail"]]) in contract
    ):
        return "false-alert"
    return None


def repair(row, decisions, head):
    key = row["id"]
    event = decisions.get(key, {})
    return (
        event.get("source") == "verified_repro"
        and event.get("kind") == "finding"
        and j.outcome(decisions, key, head) == "confirmed"
        and 0 < event["proof"]["before_exit"] < 124
    )


def match(job, row, claim):
    """Require one exact observation/evidence pair and its actual final text."""
    if len(job["findings"]) != len(job["defects"]):
        return None
    if not job["findings"] and job.get("review_result") == "clear":
        # An explicit empty report can prove absence. Other omissions may be
        # paraphrases or unlinked groups and must remain unknown.
        return row["id"]
    found = []
    for i, defect in enumerate(job["defects"], 1):
        for key, evidence in zip(
            defect["observations"], defect["evidence"], strict=True
        ):
            if key == row["id"]:
                if evidence != row["evidence"]:
                    return None
                found.append(i)
    if len(found) == 1:
        result = job["findings"][found[0] - 1]
        for item in (result, result.get("related") or {}):
            if all(item.get(k) == v for k, v in claim.items()):
                return found[0]
    return None


def derive(root, job, decisions, contract):
    groups = defaultdict(list)
    for key, kind, _, run in audits.eligible([job]):
        if (
            kind != "audit"
            or run.get("verified") is not True
            or run.get("cached") is not False
            or not j.HEX.fullmatch(run.get("context") or "")
            or not 1 <= run["chunk"] <= job["chunks"]
        ):
            continue
        try:
            claims = j.original_answer(root, run)
        except ERRORS:
            continue
        group = run["chunk"], run["context"]
        hits = set()
        for row, claim in zip(run["observations"], claims, strict=True):
            if row["evidence"] != audits.fingerprint(
                [group[1], claim["path"], claim["line"]]
            ):
                raise ValueError("inconsistent location")
            if repair(row, decisions, job["head"]):
                index = match(job, row, claim)
                if not index:
                    return {}
                hits.add(index)
        groups[group].append((run, claims, hits))

    grades = {}
    for members in groups.values():
        for run, claims, hits in members:
            key = run["id"]
            if key in decisions:
                continue
            peer = {
                i
                for other, _, indices in members
                if other["role"] != run["role"]
                for i in indices
            }
            label = None
            if hits:
                label = "caught"
            elif peer and not claims:
                label, hits = "missed", peer
            elif contract:
                label = control(contract, claims)
            if label:
                grades[key] = dict(
                    source="automatic", revision=0, label=label, targets=sorted(hits)
                )
    return grades


def binding(job, decisions):
    keys = [key for key, *_ in j.identities([job])]
    return audits.fingerprint(
        [
            audits.report_id(job),
            job.get("defects"),
            job["passes"],
            job.get("scope"),
            job.get("merge_base"),
            job.get("chunks"),
            job.get("review_version"),
            [decisions.get(key) for key in keys],
        ]
    )


def eligible(job, held):
    return (
        job.get("kind") == "review"
        and job.get("status") in evaluation.DELIVERED
        and job.get("complete") is True
        and not job.get("skipped")
        and families.family(job) not in held
        and j.SHA.fullmatch(job["head"])
        and audits.report_id(job)
    )


def load(root):
    path = root / FILE
    if path.is_file() and not path.is_symlink():
        try:
            state = json.loads(path.read_text())
            if isinstance(state, dict) and state.get("version") == 1:
                return state
        except ERRORS:
            pass
    return {}


def project(root, jobs, events):
    """Recheck job, owner, proof and report bindings between worker ticks."""
    rows = {}
    try:
        state = load(root).get("rows", {})
        if not state:
            return {}
        held, decisions = families.held(root), j.latest(events)
        for job in jobs:
            if eligible(job, held):
                rows.update(state.get(binding(job, decisions), {}))
        return rows
    except ERRORS:
        return {}


def summary(root):
    """Only aggregate numbers may cross the dashboard boundary."""
    state = load(root)
    try:
        result = {
            k: {field: state[k][field] for field in counts(Counter())}
            for k in ("current", "previous")
        }
        if state.get("last"):
            result["last"] = {
                k: state["last"][k]
                for k in ("resolved", "unresolved", "retained", "missed", "caught")
            }
        if all(
            x is None or type(x) in (int, float)
            for row in result.values()
            for x in row.values()
        ):
            return result
    except ERRORS:
        pass
    return {}


def counts(c):
    positive = c["caught"] + c["missed"]
    negative = c["clean"] + c["false-alert"]
    return dict(
        caught=c["caught"],
        missed=c["missed"],
        clean=c["clean"],
        false_alerts=c["false-alert"],
        retained=c["retained"],
        unscored=c["passes"] - positive - negative,
        recall=evaluation.ratio(c["caught"], positive),
        false_alert_rate=evaluation.ratio(c["false-alert"], negative),
    )


def refresh(root, batch):
    """Rebuild disposable grades. Bound new Git work and reuse immutable pin checks."""
    now = time.time()
    config = root / "settings.json"
    repos = json.loads(config.read_text()).get("repos", {}) if config.exists() else {}
    old = load(root)
    held, events = families.held(root), j.history(root)
    decisions = j.latest(events)
    heads = {item["head"] for item in batch["items"]} if batch else set()
    current, previous = Counter(), Counter()
    rows, pins, selected, automatic = {}, {}, [], {}
    remaining = 8
    deadline = time.monotonic() + 2
    seen = set()
    seen_runs = set()
    for job in audits.records(root):
        try:
            age = now - job.get("updated", 0)
            sampled = job.get("head") in heads
            if sampled:
                selected.append(job)
            if not sampled and not 0 <= age < 2 * WEEK:
                continue
            report = eligible(job, held)
            if not report or report in seen:
                continue
            seen.add(report)
            runs = [r for _, k, _, r in audits.eligible([job]) if k == "audit"]
            ids = {r["id"] for r in runs}
            if ids & seen_runs:
                continue
            seen_runs.update(ids)
            bucket = current if age < WEEK else previous
            if 0 <= age < 2 * WEEK:
                bucket["passes"] += len(runs)
            positive = any(
                repair(row, decisions, job["head"])
                for r in runs
                for row in r["observations"]
            )
            contract = None
            scope, base = job.get("scope", {}), job.get("merge_base")
            repo = repos.get(job["repo"])
            if (
                not positive
                and repo
                and job["chunks"] == 1
                and scope.get("mode") == "full"
                and scope.get("files") == 2
                and j.SHA.fullmatch(base or "")
            ):
                token = audits.fingerprint([repo, base, job["head"]])
                prior = old.get("pins", {}).get(token)
                if type(prior) is int and prior > now:
                    pins[token] = prior
                    continue
                if token in old.get("pins", {}) and prior is None:
                    pins[token] = None
                    continue
                if (
                    isinstance(prior, list)
                    and len(prior) == 4
                    and all(isinstance(x, str) and j.HEX.fullmatch(x) for x in prior)
                ):
                    contract = prior
                elif remaining and time.monotonic() < deadline:
                    remaining -= 1
                    try:
                        contract = pin_contract(repo, base, job["head"])
                    except ERRORS + (subprocess.SubprocessError,):
                        pins[token] = int(now) + 3600
                        # A missing object in one clone must not starve later PRs.
                        continue
                else:
                    continue
                pins[token] = contract
            if not positive and not contract:
                continue
            grades = derive(root, job, decisions, contract)
            if grades:
                rows[binding(job, decisions)] = grades
                if sampled:
                    automatic.update(grades)
                if 0 <= age < 2 * WEEK:
                    bucket.update(x["label"] for x in grades.values())
                    bucket["retained"] += len(
                        {
                            i
                            for x in grades.values()
                            for i in x["targets"]
                            if isinstance(i, int)
                        }
                    )
        except ERRORS:
            continue
    state = dict(
        version=1,
        rows=rows,
        pins=pins,
        current=counts(current),
        previous=counts(previous),
        last=old.get("last"),
    )
    if batch and batch["items"]:
        items, missing = audits.resolve(batch, selected, events, automatic)
        council = audits.council(batch, items, missing)
        pending = (
            council["pending"]
            + missing.count("finding")
            + sum(x["kind"] == "finding" and x["label"] == "unknown" for x in items)
        )
        started = batch.get("started", (root / audits.ACTIVE).stat().st_mtime)
        if not pending or now - started >= 48 * 3600:
            scores = audits.metrics(items, {}, missing)
            state["last"] = dict(
                resolved=len(items) + len(missing) - pending,
                unresolved=pending,
                retained=council["caught"],
                caught=scores["caught"],
                missed=scores["missed"],
            )
            audits.store(
                root,
                dict(
                    batch,
                    closed_at=int(now),
                    scores=scores,
                    council=council,
                    pending=pending,
                    outcomes=[
                        {k: item[k] for k in ("id", "label", "revision", "targets")}
                        for item in items
                    ],
                ),
                f"audit-sample-{batch['batch']}.json",
            )
            batch = None
    if old != state:
        audits.store(root, state, FILE)
    return batch
