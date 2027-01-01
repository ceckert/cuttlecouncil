#!/usr/bin/env python3
"""Single-user PR supervisor. Invoked by a timer, never listens on a socket."""

import sys

if __name__ == "__main__" and sys.platform == "win32":
    sys.exit("Run the supervisor inside WSL2 with Linux tools. For a local demo use python -IB demo.py.")

import argparse
import contextlib
import concurrent.futures as futures
import fcntl
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review as r
import routing
import publish
import planner
import replanning
import services
import dashboard
import history_index
import followup
import context_index
import updates
import system_one

ROOT = Path.home() / ".local/share/pr-supervisor"
CONFIG = ROOT / "settings.json"
POLL_INTERVAL = services.POLL_INTERVAL
PUBLISH_LOCK = threading.Lock()
FIELDS = (
    "number,isDraft,isCrossRepository,headRefOid,baseRefOid,headRepository,"
    "mergeStateStatus,additions,deletions,changedFiles"
)
MAX_PRIORITY_WAIT = 600
DEFAULTS = ["codex", "claude:opus", "agy:gemini-helium-medium"]
SLUG = r.SLUG


def save(path, obj):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        json.dump(obj, f, indent=2)
        f.write("\n")
    os.replace(f.name, path)


def load(path):
    return json.loads(path.read_text())


def eligible(repo, pr):
    return (
        pr.get("isDraft") is False
        and pr.get("isCrossRepository") is False
        and (pr.get("headRepository") or {}).get("nameWithOwner") == repo
        and all(
            re.fullmatch(r"[0-9a-f]{40}", pr.get(k, ""))
            for k in ("baseRefOid", "headRefOid")
        )
        and type(pr.get("number")) is int
    )


def prs(repo, *, timeout=60):
    out, _ = r.run(
        [
            "gh",
            "pr",
            "list",
            "--repo",
            repo,
            "--state",
            "open",
            "--author",
            "@me",
            "--json",
            FIELDS,
            "--limit",
            "1000",
        ],
        cwd=ROOT,
        env=r.environment(),
        timeout=timeout,
    )
    rows = json.loads(out)
    if not isinstance(rows, list) or len(rows) >= 1000:
        raise r.Failure("incomplete PR listing")
    return [pr for pr in rows if eligible(repo, pr)]


def jobfile(repo, pr):
    return ROOT / "jobs" / f"{repo}-{pr['number']}-{pr['headRefOid']}.json"


def record(path, job, status):
    now = int(time.time())
    previous = job.get("status")
    if previous in ("queued", "running", "waiting", "pending-post"):
        phase = dashboard.phase(job)
        timing = job.setdefault("seconds", {})
        timing[phase] = timing.get(phase, 0) + max(0, now - job.get("updated", now))
    job.update(status=status, updated=now)
    save(path, job)


github_origin = r.github_origin


def origin(directory):
    return github_origin(directory)[0]


class CommitFetchFailed(r.Failure):
    """Only the object fetch before planning is eligible for a second try."""


def ensure_commits(repo, base, head, directory):
    slug, url = github_origin(directory)
    if slug != repo:
        raise r.Failure("unexpected origin")
    try:
        r.rev(head, cwd=directory)
        r.rev(base, cwd=directory)
    except r.Failure:
        # Only the fetch helper can use the timer's agent. Never change
        # scanner/reviewer environments or save a socket path across logins.
        try:
            r.fetch_objects(directory, url, base, head)
        except r.Failure as exc:
            raise CommitFetchFailed("Git fetch failed") from exc
    return r.git("merge-base", base, head, cwd=directory).decode().strip()


def short_grace(job, plan, stats, diff):
    """Skip only the extra timer turn on small, low-risk, pending edits."""
    if (
        plan["depth"] == "high"
        or not 0 < plan["files"] <= 5
        or plan["changed_lines"] > 150
        or plan["assertions_removed"]
        or any(
            job.get(k) for k in ("operator_retry", "restart_retry", "evidence_retry")
        )
    ):
        return False
    signals = planner.jev_features(plan, stats=stats, diff=diff)
    if (
        signals["risks"]
        or signals["skipped_tests_added"]
        or signals["error_branches_changed"]
        or signals["is_dependency_bump"]
        or any(v for k, v in signals.items() if k.startswith("touches_"))
        or re.search(
            r"^(?:deleted file|old mode|new mode|Binary files |[-+]Subproject commit )",
            diff,
            re.M,
        )
    ):
        return False
    paths = [row.split("\t", 2)[2] for row in stats.rstrip("\0").split("\0") if row]
    if any(planner.DEP_FILE_RE.search(path) for path in paths):
        return False
    # A test edit is not a coverage result. Allow the collector its usual
    # opportunity to contribute even when the patch adds assertions.
    return not any(
        path.endswith((".go", ".ts", ".tsx")) and not context_index.is_test(path)
        for path in paths
    )


def wait_for_ci(job, config, ci):
    return (
        config.get("ci_wait")
        and not job.get("ci_deferred")
        and not job.get("ci_fast")
        and ci["pending"]
        and not ci["failed"]
        and ci["patch_percent"] is None
    )


def large_review(job):
    """Live reviews get the full budget without spending an operator retry."""
    if "large_review" not in job:
        return True
    # Honor the revision binding of an existing explicit retry-large request.
    return job.get("operator_retry") is True and job.get("large_review") == [
        job["base"],
        job["head"],
    ]


def inspect_pr(repo, job, config, *, preview=False):
    slug = config["slugs"][repo]
    directory = config["repos"][repo]
    base = ensure_commits(slug, job["base"], job["head"], directory)
    large = not preview and large_review(job)
    if config.get("planner") == "jev":
        with futures.ThreadPoolExecutor(max_workers=1) as executor:
            check = executor.submit(planner.ci, slug, job["head"])
            stats, diff = planner.read_patch(
                base, job["head"], repo=directory, large=large
            )
            plan = planner.assess(stats, diff, check.result())
        # A preview is local. A deferred job gets a fresh plan on the next poll.
        if preview:
            return base, dict(plan, classifier=dict(backend="heuristic", preview=True))
        job.pop("ci_fast", None)
        if wait_for_ci(job, config, plan["ci"]):
            registry = config.get("coverage")
            trust = registry.get(slug) if isinstance(registry, dict) else None
            if (
                not isinstance(trust, dict)
                or trust.get("workflow") != ".github/workflows/council-coverage.yml"
                or trust.get("suite") != "council-lines"
                or not short_grace(job, plan, stats, diff)
            ):
                return base, plan
            job["ci_fast"] = True
        return base, planner.apply_jev(
            plan,
            stats=stats,
            diff=diff,
            thresholds=config.get("jev_thresholds"),
            calls=job.get("calls"),
        )
    return base, planner.plan(base, job["head"], slug, repo=directory, large=large)


def pass_record(review, trace, chunk, role, depth, context):
    """Link a successful observation to its original answer, even on replay."""

    def key(*fields):
        return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()

    metadata = review.get("metadata", {})
    # Legacy cache answers have no attempt ID. Bind the synthetic reference
    # to the answer itself and mark it as cached, never as a new trial.
    origin = review.get("attempt_id") or key("legacy", trace.get("digest"), review)
    observations = [
        dict(
            id=key(origin, i, item),
            index=i,
            evidence=key(context, item["path"], item["line"]),
            severity=item["severity"],
        )
        for i, item in enumerate(review["findings"])
    ]
    return dict(
        id=origin,
        provider=review["provider"],
        model=metadata.get("model"),
        effort=metadata.get("reasoning effort", depth),
        role=role,
        chunk=chunk,
        digest=trace.get("digest"),
        context=context,
        cached=trace.get("cached", True),
        seconds=review.get("seconds"),
        verified=review.get("evidence_checked", False),
        observations=observations,
    )


def chunk_scope(slug, job):
    # Keep ordinary retry caching head-local. A cross-head hit must prove its
    # origin independently, never fall through to a global prompt cache.
    return json.dumps(
        [
            slug,
            job["number"],
            job["head"],
            job["base"],
            job["merge_base"],
            job["policy"],
        ]
    )


def verified_panel(prior, panel, slug, plan, prompt, index, context):
    """Reconstruct every clean pass from its original evidence-checked cache."""
    results = []
    try:
        for seat, entry in zip(plan["seats"], panel, strict=True):
            digest = routing.prompt_digest(
                chunk_scope(slug, prior),
                plan["depth"],
                planner.instruction(plan, seat) + prompt,
            )
            path = ROOT / (digest + ".review.json")
            if path.is_symlink() or entry["digest"] != digest:
                return None
            answer = load(path)
            if (
                answer["evidence_checked"] is not True
                or not isinstance(answer["metadata"], dict)
                or answer["findings"] != []
                or not re.fullmatch("[0-9a-f]{64}", answer["attempt_id"])
                or entry
                != pass_record(
                    answer,
                    dict(digest=digest, cached=False),
                    entry["chunk"],
                    seat["role"],
                    plan["depth"],
                    context,
                )
            ):
                return None
            results.append(answer)
    except (OSError, TypeError, ValueError, KeyError, AttributeError):
        return None
    return results


def abstention_key(slug, job, instructions, parts, index, seat):
    """Identify one withheld pass without storing its prompt or evidence."""
    prompt = planner.instruction(instructions, seat) + parts[index - 1][0]
    return dict(
        chunk=index,
        role=seat["role"],
        digest=routing.prompt_digest(
            json.dumps([chunk_scope(slug, job), index, seat["role"]]),
            instructions["depth"],
            prompt,
        ),
    )


def citation_gaps(job, slug, plan, instructions, parts):
    """Revalidate withheld passes against this exact revision before any reuse."""
    gaps = {}
    retry = job.get("evidence_retry")
    extra = job.get("withheld_citations", [])
    if not isinstance(extra, list):
        raise publish.UnverifiedEvidence("invalid citation gaps")
    prior = job.get("citation_abstention")
    if "citation_abstention" in job and (not isinstance(prior, dict) or retry != "unconfirmed"):
        raise publish.UnverifiedEvidence("invalid citation abstention")
    if extra and not (prior or retry == "verified"):
        raise publish.UnverifiedEvidence("missing completed citation attempt")
    seats = plan["seats"]
    for gap in ([prior] if prior is not None else []) + extra:
        if not isinstance(gap, dict):
            raise publish.UnverifiedEvidence("invalid citation gap")
        index, role = gap.get("chunk"), gap.get("role")
        seat = next((s for s in seats if s["role"] == role), None)
        if (
            type(index) is not int
            or not 1 <= index <= len(parts)
            or seat is None
            or role in gaps.get(index, ())
            or (gap is not prior and (seat is seats[0] or role == "correctness"))
            or gap != abstention_key(slug, job, instructions, parts, index, seat)
        ):
            raise publish.UnverifiedEvidence("citation abstention no longer matches")
        gaps.setdefault(index, set()).add(role)
    return gaps


class RepeatChecks:
    """Refresh only otherwise eligible repeat work. Never sleep or run Jev again."""

    def __init__(self, slug, job):
        self.slug = slug
        self.job = job
        self.last = None
        self.retry = False
        self.job.pop("ci_refresh", None)

    def __call__(self, prior):
        info = self.job.setdefault("ci_refresh", dict(attempts=0))
        if info["attempts"] and info["baseline"] != prior["head"]:
            return False
        if info["attempts"] and not self.ready():
            return info["result"] == "passed"
        result = planner.refresh_pair(self.slug, prior, self.job)
        self.last = time.monotonic()
        info.update(
            baseline=prior["head"], attempts=info["attempts"] + 1, result=result
        )
        self.retry = result == "pending" and info["attempts"] == 1
        return result == "passed"

    def ready(self):
        return self.retry and time.monotonic() - self.last >= POLL_INTERVAL


def handle_pr(repo, job, config, guard=None, report=None):
    head = job["head"]
    calls = job.setdefault("calls", dict(reviewer=0, jev=0))
    job["ci_policy"] = 1
    job.pop("ci_fast", None)
    base, plan = inspect_pr(repo, job, config)
    # One chance per head for CI evidence to arrive. Keep the worker available
    # for other PRs and use the ordinary eligibility checks on the next poll.
    if wait_for_ci(job, config, plan["ci"]):
        job.update(ci_deferred=True, plan=plan, merge_base=base)
        return "ci_deferred"
    directory = config["repos"][repo]
    topics = r.plan(base, head, repo=directory)
    job.update(
        plan=plan,
        focus=topics,
        merge_base=base,
        reviewers=[],
        models=[],
        skipped=[],
        passes=[],
        hint_contexts={},
        review_version=r.REVIEW_VERSION,
    )
    focus = (
        ("Pay particular attention to " + ", ".join(topics) + ".\n") if topics else ""
    )
    if report:
        report(stage="Scanning patch")
    claims = []
    links = {}
    job.pop("defects", None)
    job.pop("findings", None)
    job.pop("reuse", None)
    job.pop("repair_shadow", None)
    if not job.get("evidence_retry"):
        job.pop("citation_repair", None)
    job.pop("replan_shadow", None)
    job.update(policy=followup.policy(config, repo), complete=False)

    lock = threading.Lock()
    retry_owner = None

    def claim_evidence_retry(step):
        nonlocal retry_owner
        with lock:
            if job.get("evidence_retry"):
                return False
            retry_owner = step
            job["evidence_retry"] = "unconfirmed"
            return True

    prepared = None
    index_task = None
    slug = config["slugs"][repo]
    trust = config.get("coverage")
    hits = {}
    refresh = RepeatChecks(slug, job)

    def index_patch(inputs):
        with tempfile.TemporaryDirectory() as private:
            return context_index.build(
                directory,
                slug,
                head,
                inputs,
                private,
                trust.get(slug) if isinstance(trust, dict) else None,
                hits=hits,
            )

    def select(paths, raw):
        nonlocal prepared, index_task
        prepared = paths, raw
        # Overlap the exact-head CI read and local source index with selection,
        # fragment preparation and scans. Neither task can dispatch reviewers.
        index_task = executor.submit(index_patch, prepared)
        job["scope"], selected = followup.select(
            ROOT, config, job, paths, raw, refresh=refresh
        )
        return selected

    with tempfile.TemporaryDirectory() as cwd:
        hinted = set()
        with futures.ThreadPoolExecutor(max_workers=1) as executor:
            parts = r.prepare(
                base,
                head,
                cwd,
                focus,
                repo=directory,
                select=select,
                hinted=hinted,
                links=links,
                large=large_review(job),
            )
            job["context"] = (
                index_task.result() if index_task else index_patch(prepared)
            )
        job["chunks"] = len(parts)
        delta_anchors = set()
        prior = replanning.observe(
            ROOT, config, job, parts, prepared, verified_panel, delta_anchors
        )
        probes = []
        job["release_context"] = []
        checks = context_index.review_checks(
            directory, head, parts, cwd, coverage=job["release_context"]
        )
        job["review_checks"] = []
        for index, (prompt, anchors) in enumerate(parts, 1):
            prefix, targets = context_index.target_tests(
                anchors, hits, plan, delta_anchors
            )
            extra, tags = context_index.check_prompt(anchors, checks)
            prefix += extra
            job["review_checks"] = sorted(set(job["review_checks"]).union(tags))
            prefix += followup.repeat_focus(config, job, prior, anchors, delta_anchors)
            if not prefix:
                continue
            # Bind the probe to every prompt digest, citation and reuse check.
            r.scan(prefix + prompt, cwd, paths=prepared[0] if prepared else ())
            parts[index - 1] = (prefix + prompt, anchors)
            if targets:
                probes.append(dict(chunk=index, **targets))
            shadow = job.get("replan_shadow", {}).get("chunks", [])
            if index in shadow:
                shadow.remove(index)
        job["test_probes"] = probes
        replanning.freeze(job, prior, probes)
        multi = config.get("incremental") and len(parts) > 1
        scope = chunk_scope(slug, job) if multi else slug
        instructions = followup.chunk_plan(plan) if multi else plan
        gaps = citation_gaps(job, slug, plan, instructions, parts)
        baseline = None
        allow_reuse = multi and b"Subproject commit " not in prepared[1]
        for index, (prompt, anchors) in enumerate(parts, 1):
            if allow_reuse and (index == 1 or (baseline is None and refresh.ready())):
                baseline = followup.reusable_baseline(ROOT, config, job, refresh=refresh)
                # A structural mismatch cannot benefit from polling again.
                if refresh.ready():
                    refresh.retry = False
            seats = plan["seats"]
            context = hashlib.sha256(
                (config["slugs"][repo] + "\0" + prompt).encode()
            ).hexdigest()
            if index in hinted:
                job["hint_contexts"][str(index)] = context
            replay_gap = gaps.get(index, set())
            # Snapshot before dispatch. A sibling still attempting repair cannot
            # authorize an omission, regardless of thread completion order.
            repaired = job.get("evidence_retry") == "verified" or (
                "citation_abstention" in job and job["citation_abstention"]["chunk"] < index
            )
            panels = (
                [] if replay_gap else followup.unchanged_panels(baseline, index, prompt, anchors)
            )
            matched = None
            for panel in panels:
                prior = baseline[0]
                answers = verified_panel(
                    prior, panel, slug, instructions, prompt, index, context
                )
                if answers:
                    matched = (panel, answers)
                    break
            if matched:
                panel, answers = matched
                prior = baseline[0]
                if guard:
                    guard()
                info = job.setdefault(
                    "reuse", dict(baseline=prior["head"], chunks=[], passes=0)
                )
                info["chunks"].append(index)
                info["passes"] += len(answers)
                for entry, answer in zip(panel, answers):
                    job["passes"].append(dict(entry, chunk=index, cached=True))
                    job["reviewers"].append(entry["provider"])
                    job["models"].append(
                        dict(answer["metadata"], chunk=index, role=entry["role"])
                    )
                continue
            claimed = set()
            timings = [{} for _ in seats]
            traces = [{} for _ in seats]
            admitted = threading.Event()

            def run_seat(position, seat):
                nonlocal retry_owner
                step = (index - 1) * len(seats) + position

                def progress(**fields):
                    if report:
                        with lock:
                            report(
                                chunk=index,
                                role=seat["role"],
                                step=step,
                                total=len(parts) * len(seats),
                                **fields,
                            )

                if guard:
                    guard()
                if seat["role"] in replay_gap:
                    raise publish.UnconfirmedCitation("previously withheld citations")
                with tempfile.TemporaryDirectory() as private:
                    try:
                        result = routing.dispatch(
                            config,
                            ROOT,
                            planner.instruction(instructions, seat) + prompt,
                            private,
                            save,
                            guard=(
                                guard.before_call
                                if isinstance(guard, RevisionGuard)
                                else guard
                            ),
                            claim_evidence_retry=partial(claim_evidence_retry, step),
                            activity=progress,
                            timing=timings[position - 1],
                            trace=traces[position - 1],
                            admitted=admitted.set if position == 1 else None,
                            effort=plan["depth"],
                            preferred=seat["preferred"],
                            claimed=claimed,
                            anchors=anchors,
                            scope=scope,
                            notify=lambda message: notify(config, message),
                        )
                    except (publish.UnverifiedEvidence, publish.InvalidLocation) as exc:
                        with lock:
                            if isinstance(exc, publish.UnconfirmedCitation):
                                if retry_owner != step:
                                    raise publish.UnverifiedEvidence(
                                        "unexpected citation abstention"
                                    ) from exc
                                job["citation_abstention"] = abstention_key(
                                    slug, job, instructions, parts, index, seat
                                )
                                retry_owner = None
                            reason = (
                                "evidence_mismatch"
                                if isinstance(exc, publish.UnverifiedEvidence)
                                else "invalid_location"
                            )
                            detail = dict(chunk=index, role=seat["role"], reason=reason)
                            locs = getattr(exc, "locations", None)
                            if locs:
                                detail["count"] = len(locs)
                            job.setdefault("evidence_failures", []).append(detail)
                            if (
                                repaired and position > 1 and seat["role"] != "correctness"
                                and isinstance(exc, publish.QuoteMismatch)
                            ):
                                # No new call. Discard the entire disputed answer,
                                # including any other claims that did verify.
                                job.setdefault("withheld_citations", []).append(
                                    abstention_key(slug, job, instructions, parts, index, seat)
                                )
                                raise publish.UnconfirmedCitation(
                                    "optional citations withheld"
                                ) from exc
                        raise
                with lock:
                    if retry_owner == step:
                        job["evidence_retry"] = "verified"
                return result

            # Never skip the correctness pass. Collect every exception before
            # deciding whether a quota deferral is recoverable.
            capacity = config.get("pass_capacity", lambda: len(config["providers"]))()
            width = max(1, min(capacity, len(seats), 3))
            results = []
            with futures.ThreadPoolExecutor(max_workers=width) as pool:
                for offset in range(0, len(seats), width):
                    wave = []
                    for i in range(offset, min(offset + width, len(seats))):
                        future = pool.submit(run_seat, i + 1, seats[i])
                        wave.append(future)
                        if i == 0 and width > 1:
                            # Wait only for the mandatory provider claim, not
                            # inference. A cache hit or early failure also
                            # wakes us, so no optional worker can be stranded.
                            future.add_done_callback(lambda _: admitted.set())
                            admitted.wait()
                            if future.done() and not isinstance(
                                future.exception(), (type(None), publish.UnconfirmedCitation)
                            ):
                                break
                    errors = [f.exception() for f in wave]
                    for i in range(offset, offset + len(wave)):
                        if "citation_repair" in timings[i]:
                            job["citation_repair"] = timings[i]["citation_repair"]
                        calls["reviewer"] += timings[i].get("calls", 0)
                        timing = job.setdefault("seconds", {})
                        timing["model"] = timing.get("model", 0) + timings[i].get(
                            "model", 0
                        )
                    for i, future in enumerate(wave, offset):
                        if future.exception() is None:
                            review = future.result()
                            run = pass_record(
                                review,
                                traces[i],
                                index,
                                seats[i]["role"],
                                plan["depth"],
                                context,
                            )
                            job["passes"].append(run)
                            for finding, row in zip(
                                review["findings"], run["observations"], strict=True
                            ):
                                claims.append((finding, row, run["verified"] is True))
                    for error in errors:
                        if error and not isinstance(
                            error,
                            (routing.Deferred, PollUnavailable, publish.UnconfirmedCitation),
                        ):
                            raise error
                    # A completed abstention releases the in-flight owner,
                    # never the per-head budget. Interrupting repair still stops.
                    if retry_owner and job["evidence_retry"] == "unconfirmed":
                        raise publish.UnverifiedEvidence("evidence retry did not complete")
                    for i, future in enumerate(wave, offset):
                        try:
                            results.append(future.result())
                        except publish.UnconfirmedCitation:
                            job["skipped"].append(
                                dict(chunk=index, role=seats[i]["role"], reason="unconfirmed citations")
                            )
                            results.append(None)
                        except routing.Deferred:
                            if i == 0:
                                attempts = timings[i].get("calls", 0)
                                if (
                                    attempts
                                    and timings[i].get("malformed") == attempts
                                    and not job.get("validation_deferred")
                                    and not job.get("evidence_retry")
                                    and not job.get("operator_retry")
                                ):
                                    raise MalformedResponse from None
                                raise
                            job["skipped"].append(
                                dict(chunk=index, role=seats[i]["role"], reason="no other eligible provider")
                            )
                            results.append(None)
            for seat, review in zip(seats, results):
                if review is None:
                    continue
                job["reviewers"].append(review["provider"])
                job["models"].append(
                    dict(review.get("metadata", {}), chunk=index, role=seat["role"])
                )
    job["findings"], job["defects"] = publish.defect_report(claims, links)
    job["complete"] = not job["skipped"] and len(job["reviewers"]) == len(parts) * len(
        plan["seats"]
    )
    if "citation_abstention" in job or job.get("withheld_citations"):
        verified = [p for p in job["passes"] if p["verified"] is True]
        covered = {p["chunk"] for p in verified}
        primary = {p["chunk"] for p in verified if p["role"] == "correctness"}
        disputed = {gap["chunk"] for gap in job.get("withheld_citations", [])}
        if (
            not claims or len(covered) != len(parts) or not disputed <= primary
            or not all(ok for _, _, ok in claims)
        ):
            raise publish.UnverifiedEvidence("retry did not confirm all cited lines")
    return "findings" if claims else "clear"


def result(config, repo, number):
    slug = config["slugs"][repo]
    pr = publish.api(f"repos/{slug}/pulls/{number}")
    sha = pr["head"]["sha"]
    if (
        not re.fullmatch(r"[a-f0-9]{40}", sha)
        or pr["number"] != number
        or pr["base"]["repo"]["full_name"] != slug
    ):
        raise r.Failure("unexpected GitHub revision")
    path = jobfile(repo, dict(number=number, headRefOid=sha))
    data = dict(
        repository=slug,
        number=number,
        head=sha,
        pr_state=pr["state"],
        draft=pr["draft"],
        status="unseen",
    )
    if path.exists():
        job = dashboard.project_retry(ROOT, path, load(path), config)
        pending = dashboard.phase(job) == "retry"
        data.update(
            retry_pending=pending,
            waived=dashboard.waived(ROOT, path, job, slug),
            job_id=path.stem,
            status=job["status"],
            updated=job["updated"],
            seconds=job.get("seconds", {}),
            progress=dashboard.progress(job, time.time()),
            reviewers=job.get("reviewers", list(job.get("results", {}))),
            findings=(
                len(job["findings"])
                if "findings" in job
                else 0 if job["status"] == "clear" else None
            ),
            url=job.get("url"),
            error=job.get("error"),
            security=job.get("security"),
            skipped=job.get("skipped", []),
            scope=job.get("scope"),
            reuse=job.get("reuse"),
            complete=job.get("complete", False),
            waiting_for_ci=job["status"] == "queued"
            and not pending
            and job.get("ci_deferred", False)
            and "review_result" not in job,
        )
        if job.get("kind") == "review" and (
            job.get("repo"), job.get("number"), job.get("head")
        ) == (repo, number, sha):
            import outcomes

            data["review_checks"] = job.get("review_checks", [])
            data["release_context"] = job.get("release_context", [])
            data["second_opinion"] = outcomes.peer_check(ROOT, config, job)
    return data


class MalformedResponse(r.Failure):
    """All attempted mandatory reviewers returned malformed output."""


class Superseded(Exception):
    """A successful background poll no longer includes this revision."""


class PollUnavailable(Exception):
    """Skip further calls until a successful poll confirms eligibility."""


def execute(path, config, guard=None):
    job = load(path)
    repo = job["repo"]

    def report(**fields):
        # Preserve phase start time while exposing live state to local readers.
        job["live"] = dict(since=int(time.time()), **fields)
        save(path, job)

    if job["status"] == "queued" and job.get("restart_pending"):
        # Verify at dispatch, after any queue wait. A failed probe leaves the
        # durable request for the next batch without spending a reviewer call.
        try:
            if guard is None or (ROOT / "paused").exists():
                return "queued"
            base = None
            if can_restart(path, job):
                base, _ = retry_base(guard.config, job)
            if (
                (ROOT / "paused").exists()
                or load(path) != job
                or load(CONFIG) != guard.config
            ):
                return "queued"
        except (r.Failure, OSError, ValueError, TypeError, KeyError, AttributeError):
            return "queued"
        del job["restart_pending"]
        if not base:
            record(path, job, "interrupted")
            return "interrupted"
        # The running transition below persists this marker atomically.
        job.update(restart_retry=True, base=base)
        job.pop("error", None)
        job.pop("retry_after", None)

    job.pop("live", None)
    publishing = job["status"] == "pending-post"
    if not publishing:
        record(path, job, "running")
        job.pop("poll_deferred", None)
        job.pop("fetch_pending", None)
    try:
        if publishing:
            status = job.get("review_result", "findings")
        else:
            if guard:
                guard()
            try:
                status = handle_pr(repo, job, config, guard, report=report)
            finally:
                job.pop("live", None)
        if status == "ci_deferred":
            record(path, job, "queued")
            return status
        job["review_result"] = status
        if config.get("post_findings") and (
            status == "findings" or (status == "clear" and config.get("receipts"))
        ):
            publishing = True
            record(path, job, "pending-post")
            with PUBLISH_LOCK:
                if (ROOT / "paused").exists():
                    return "pending-post"
                url = publish.post(job, config["slugs"][repo], root=ROOT)
            status = (
                ("posted" if status == "findings" else "clear") if url else "superseded"
            )
            if url:
                job["url"] = url
        job.pop("error", None)
        job.pop("retry_after", None)
    except MalformedResponse:
        # Recover once after the short response cooldown. Evidence failures
        # never enter this path and a new poll must still admit this revision.
        job.update(
            validation_deferred=True,
            retry_after=int(time.time()) + routing.RESPONSE_BACKOFF[0],
        )
        record(path, job, "queued")
        return "validation_deferred"
    except CommitFetchFailed as exc:
        if not job.get("fetch_deferred") and not job.get("chunks"):
            job.update(fetch_deferred=True, fetch_pending=True)
            record(path, job, "queued")
            return "fetch_deferred"
        job["error"] = str(exc)
        status = "incomplete"
    except r.SecurityHold as exc:
        status = "security_hold"
        job.update(error=str(exc), security=exc.details)
    except Superseded:
        status = "superseded"
    except PollUnavailable:
        job["poll_deferred"] = True
        status = "queued"
    except routing.Deferred as exc:
        job.update(error=str(exc), retry_after=int(time.time()) + 600)
        status = "waiting"
    except Exception as exc:
        job["error"] = r.clean(str(exc))[:1000]
        status = "incomplete"
        if publishing:
            tries = job.get("post_attempts", 0) + 1
            job["post_attempts"] = tries
            if tries < 4:
                status = "pending-post"
                job["retry_after"] = int(time.time()) + 120 * 2**tries
    record(path, job, status)
    print(path.stem, status, flush=True)
    if status in (
        "findings",
        "incomplete",
        "posted",
        "security_hold",
    ):
        notify(config, f"{repo} {job['number']} {status} — cuttlecouncil latest")
    return status


def notify(config, message):
    if config.get("notify") and sys.platform == "darwin":
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                [
                    "/usr/bin/osascript",
                    "-e",
                    'on run argv\ndisplay notification (item 1 of argv) with title "CuttleCouncil"\nend run',
                    message,
                ],
                check=False,
                timeout=5,
            )


def approved_by_human(pr, sha):
    """Only current independent writer opinions count, never an aggregate decision."""
    if (
        pr["state"] != "OPEN"
        or pr["isDraft"] is not False
        or pr["headRefOid"] != sha
        or not pr["author"]["login"]
    ):
        return False
    opinions = pr["latestOpinionatedReviews"]
    if opinions["pageInfo"]["hasNextPage"] is not False:
        return False
    approved = False
    for review in opinions["nodes"]:
        if review["state"] == "CHANGES_REQUESTED":
            return False
        user = review.get("author") or {}
        login = user.get("login")
        if (
            review["state"] == "APPROVED"
            and (review.get("commit") or {}).get("oid") == sha
            and user.get("__typename") == "User"
            and login
            and not login.lower().endswith("[bot]")
            and login.lower() != pr["author"]["login"].lower()
        ):
            approved = True
    return approved


def approval_snapshot(slug, candidates):
    """One bounded metadata query per affected repo. Never affect job admission."""
    if not candidates:
        return {}
    fields = """
        state isDraft headRefOid author { login }
        latestOpinionatedReviews(first:100, writersOnly:true) {
          pageInfo { hasNextPage }
          nodes { state author { __typename login } commit { oid } }
        }
    """
    selections = " ".join(
        f"p{n}:pullRequest(number:{n}) {{ {fields} }}" for n in candidates
    )
    owner, name = slug.split("/")
    query = (
        "query($owner:String!, $name:String!){repository(owner:$owner,name:$name){"
        + selections + "}}"
    )
    try:
        result = publish.api(
            "graphql", body=dict(query=query, variables=dict(owner=owner, name=name)),
            timeout=10,
        )
        if result.get("errors"):
            return {}
        repo = result["data"]["repository"]
        return {
            path.stem: dashboard.job_fingerprint(job, slug)
            for n, (path, job) in candidates.items()
            if approved_by_human(repo[f"p{n}"], job["head"])
        }
    except (r.Failure, OSError, ValueError, KeyError, TypeError, AttributeError):
        # An unavailable approval check leaves the original alert visible.
        return {}


def discover(config, seed=False):
    """Only create missing jobs. Each existing job belongs to one worker."""
    valid = set()
    priorities = {}
    health = {}
    # Keep the last successful poll per repo if a later poll fails.
    health_path = ROOT / "health.json"
    approvals = {}
    prior_health = dashboard.read(health_path)
    previous = prior_health.get("heads", {})
    previous_eligible = prior_health.get("eligible")
    heads = {repo: previous[repo] for repo in config["repos"] if repo in previous}
    for repo in config["repos"]:
        try:
            found = prs(config["slugs"][repo])
            health[repo] = len(found)
            candidates = {}
            for pr in found:
                path = jobfile(repo, pr)
                valid.add(path)
                priorities[path.name] = queue_hint(pr)
                if not path.exists():
                    job = dict(
                        kind="review",
                        repo=repo,
                        number=pr["number"],
                        head=pr["headRefOid"],
                        base=pr["baseRefOid"],
                    )
                    record(path, job, "baseline" if seed else "queued")
                elif not seed:
                    job = dashboard.project_retry(ROOT, path, load(path), config)
                    if (
                        dashboard.can_acknowledge(job)
                        and job["head"] == pr["headRefOid"]
                        and job["number"] == pr["number"]
                        and job["repo"] == repo
                    ):
                        candidates[pr["number"]] = (path, job)
            heads[repo] = {str(pr["number"]): pr["headRefOid"] for pr in found}
            approvals.update(approval_snapshot(config["slugs"][repo], candidates))
        except Exception as exc:
            health[repo] = str(exc)
    save(
        health_path,
        dict(
            time=int(time.time()),
            eligible=health,
            heads=heads,
            approvals=approvals,
            priorities=priorities,
        ),
    )
    if health != previous_eligible:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        print(stamp, health, flush=True)
    return valid, health


def reconcile_stale_jobs(valid, health, *, unowned=None):
    """Mark queued/running jobs whose PRs are no longer eligible as superseded.

    Only runs under supervisor.lock and only for repos whose latest poll
    returned an integer count (never after a failed poll).
    """
    jobs_dir = ROOT / "jobs"
    if not jobs_dir.is_dir():
        return 0
    marked = 0
    # During a batch the scheduler supplies only paths it still owns.
    candidates = jobs_dir.glob("*.json") if unowned is None else unowned
    for path in candidates:
        if path in valid:
            continue
        try:
            job = load(path)
        except (OSError, ValueError):
            continue
        repo = job.get("repo")
        if (
            type(health.get(repo)) is int
            and job.get("kind") == "review"
            and (
                job.get("status") in ("queued", "waiting", "pending-post")
                or (unowned is None and job.get("status") == "running")
            )
        ):
            record(path, job, "superseded")
            marked += 1
    return marked


class LatestPoll:
    """Publish one complete snapshot at a time. Never mutate worker-owned jobs."""

    def __init__(self, snapshot):
        self.snapshot = snapshot

    def check(self, path, repo):
        valid, health = self.snapshot
        if type(health.get(repo)) is not int:
            raise PollUnavailable
        if path not in valid:
            raise Superseded


class RevisionGuard:
    """Use the background poll, refreshing between calls if it hasn't advanced."""

    def __init__(self, latest, path, config):
        self.latest = latest
        self.path = path
        self.config = config
        self.repo = load(path)["repo"]
        self.previous = None
        self.lock = threading.Lock()
        self.superseded = False

    def __call__(self):
        if self.superseded:
            raise Superseded
        self.latest.check(self.path, self.repo)

    def before_call(self):
        # Runs after a provider becomes free, outside the router's condition.
        # Cache hits and passes that could not obtain a provider cost no probe.
        with self.lock:
            snapshot = self.latest.snapshot
            self()
            if self.previous is snapshot:
                try:
                    found = prs(self.config["slugs"][self.repo], timeout=15)
                except (r.Failure, OSError, ValueError, KeyError, TypeError) as exc:
                    raise PollUnavailable from exc
                if not any(jobfile(self.repo, pr) == self.path for pr in found):
                    self.superseded = True
                    raise Superseded
                self()
            self.previous = snapshot


@contextlib.contextmanager
def poll_while_busy(config, latest):
    stop = threading.Event()

    def poll():
        while not stop.wait(POLL_INTERVAL):
            if (ROOT / "paused").exists():
                break
            latest.snapshot = discover(config)

    thread = threading.Thread(target=poll, name="pr-discovery")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def queue_hint(pr):
    """Keep only small ordering hints. Never infer eligibility from them."""
    hint = dict(state=pr.get("mergeStateStatus"))
    sizes = [pr.get(k) for k in ("additions", "deletions", "changedFiles")]
    if all(type(n) is int and n >= 0 for n in sizes):
        hint.update(lines=sizes[0] + sizes[1], files=sizes[2])
    return hint


def queue_priority(job, hint, now):
    updated = job.get("updated", now)
    if job.get("status") == "pending-post":
        return (0, updated)
    if now - updated >= MAX_PRIORITY_WAIT or job.get("operator_retry") is True:
        return (1, updated)
    plan = job.get("plan") or {}
    ci = plan.get("ci") or {}
    state = hint.get("state")
    if state == "CLEAN":
        tier = 2
    elif state in ("BLOCKED", "DIRTY", "BEHIND", "UNSTABLE") or ci.get("failed"):
        tier = 4
    elif ci.get("checks") and not ci.get("pending"):
        tier = 2
    else:
        tier = 3
    lines = hint.get("lines", plan.get("changed_lines"))
    files = hint.get("files", plan.get("files"))
    return (
        tier,
        lines if type(lines) is int else 10**9,
        files if type(files) is int else 10**9,
        updated,
    )


def can_restart(path, job):
    """Apply the ordinary retry exclusions and reject any sign of delivery."""
    return (
        job.get("kind") == "review"
        and type(job.get("number")) is int
        and isinstance(job.get("head"), str)
        and re.fullmatch("[0-9a-f]{40}", job["head"])
        and path == jobfile(job["repo"], dict(number=job["number"], headRefOid=job["head"]))
        and dashboard.can_retry(dict(job, status="interrupted"))
        and not job.get("complete")
        and not any(key in job for key in (
            "restart_retry", "one_time_inspection", "findings", "large_review",
        ))
    )


def ready(snapshot, seen, *, recover=False):
    valid, health = snapshot
    todo = []
    priorities = dashboard.read(ROOT / "health.json").get("priorities", {})
    now = time.time()
    for path in ((ROOT / "jobs").glob("*.json") if recover else valid):
        if path in seen:
            continue
        job = load(path)
        if job["kind"] != "review":
            continue
        if recover and job["status"] == "running":
            # Only the lock owner, before launching any workers, can infer
            # abandonment. Never sweep historical interrupted jobs for retries.
            if can_restart(path, job):
                job.pop("live", None)
                job["restart_pending"] = True
                record(path, job, "queued")
            else:
                record(path, job, "interrupted")
        # Previous versions paused after successful source scans. Re-admit
        # only a currently eligible head, through the normal full scan path.
        if (
            recover
            and path in valid
            and type(health.get(job["repo"])) is int
            and job["status"] == "inspection_required"
            and path
            == ROOT / "jobs" / f"{job['repo']}-{job['number']}-{job['head']}.json"
        ):
            job.pop("security", None)
            job.pop("error", None)
            record(path, job, "queued")
        # A draft can become eligible again at the same head. Never revive a
        # started job, delivery, approval or failed review through this path.
        if (
            path in valid
            and type(health.get(job["repo"])) is int
            and followup.unstarted(job)
            and path
            == ROOT / "jobs" / f"{job['repo']}-{job['number']}-{job['head']}.json"
        ):
            record(path, job, "queued")
        if job["status"] not in ("queued", "waiting", "pending-post"):
            continue
        if type(health.get(job["repo"])) is not int:
            continue
        if path not in valid:
            record(path, job, "superseded")
        elif job.get("retry_after", 0) <= now:
            todo.append((queue_priority(job, priorities.get(path.name, {}), now), path))
    return schedule(todo, len(seen))


def schedule(todo, admitted):
    """Two short-first admissions, then protect the oldest substantial job.

    Delivery, explicit retries and the ten-minute FIFO escape stay first.
    Carry the phase over poll refills without changing the worker budget.
    """
    ranked = sorted(todo)

    # Use file count to break the line-only preference for tiny, broad edits.
    def lane(item):
        key, _ = item
        if key[0] < 2:
            return 0
        if key[0] == 2 and key[1] <= 80 and key[2] <= 4:
            return 1
        return 2

    protected = iter(
        sorted(
            (key[-1], path)
            for key, path in ranked
            if key[0] in (2, 3) and (300 <= key[1] < 10**9 or 10 <= key[2] < 10**9)
        )
    )
    result, chosen = [], set()
    for item in sorted(ranked, key=lane):
        key, path = item
        if path in chosen:
            continue
        if key[0] >= 2 and (admitted + len(result)) % 3 == 2:
            large = next((p for _, p in protected if p not in chosen), None)
            if large is not None:
                result.append(large)
                chosen.add(large)
        if path not in chosen:
            result.append(path)
            chosen.add(path)
    return result


def tick(config, seed=False):
    if (ROOT / "paused").exists():
        return
    with (ROOT / "supervisor.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if not seed:
            try:
                import autogrades

                autogrades.activation(ROOT)
                autogrades.activation(ROOT, autogrades.CI_START)
            except (OSError, ValueError, ImportError):
                pass
        latest = LatestPoll(discover(config, seed))
        if seed:
            return
        reconcile_stale_jobs(*latest.snapshot)
        admit_approvals()
        admit_retries(config, latest.snapshot)
        todo = ready(latest.snapshot, set(), recover=True)
        with futures.ThreadPoolExecutor(max_workers=1) as maintenance:
            if config.get("coverage"):
                import late_coverage

                maintenance.submit(late_coverage.background, ROOT, config)
            if todo:
                with poll_while_busy(config, latest):
                    run_batch(todo, config, latest)
        # Optional local measurement must never block delivery or polling.
        try:
            import audits

            audits.collect(ROOT)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError):
            pass

        try:
            history_index.refresh(ROOT)
        except history_index.ERRORS:
            pass

        if not todo:
            try:
                import outcomes

                outcomes.collect(ROOT, config)
                outcomes.refresh(ROOT, config)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError, r.Failure):
                pass


def run_batch(paths, config, latest):
    """Refill from the ranked queue. Keep family limits in the router."""
    width = max(1, len({p.partition(":")[0] for p in config.get("providers", [])}))
    # A single extra pipeline slot overlaps Git, CI, scans and posting with
    # inference. It confers no provider claim or permission to bypass quota.
    drain = (ROOT / "drain").is_file()
    slots = width + int(drain)
    window = 12 if drain else 6
    snapshot = latest.snapshot
    tracked = set(snapshot[0]).union(paths)
    pending = iter(paths)
    active = {}

    # Re-evaluate spare capacity for each chunk. Keep the original config
    # untouched so saved operator confirmations can be verified mid-batch.
    def pass_capacity():
        if drain:
            return max(1, width - max(0, len(active) - 1))
        return width if len(active) <= 1 else 1

    worker_config = dict(config, pass_capacity=pass_capacity)
    seen = set()
    deferred_on = {}
    # Reserve before submission so concurrent workers cannot overrun the cap.
    # Only pre-review deferrals return a slot.
    remaining = window
    # Drain periodically so service upgrades and source approvals can obtain
    # the supervisor lock even with a continuous stream of new revisions.
    renewals = 8
    accepting = True
    with futures.ThreadPoolExecutor(
        max_workers=slots, thread_name_prefix="review"
    ) as workers:
        while True:
            if latest.snapshot is not snapshot:
                snapshot = latest.snapshot
                tracked.update(snapshot[0])
                reconcile_stale_jobs(
                    *snapshot, unowned=tracked.difference(active.values())
                )
                if drain and accepting and (remaining or renewals):
                    admit_retries(config, snapshot, exclude=active.values())
                if renewals and any(type(v) is int for v in snapshot[1].values()):
                    renewals -= 1
                    # Keep in-flight reservations. Never carry idle credits
                    # forward or rerun an already admitted revision.
                    remaining = window - len(active)
                # A poll published during inspection may predate the deferral.
                # Only release the head on a subsequent complete snapshot.
                for path, poll in list(deferred_on.items()):
                    if poll is not snapshot:
                        seen.remove(path)
                        del deferred_on[path]
                pending = iter(ready(snapshot, seen))
            while accepting and len(active) < slots and remaining > 0:
                if (ROOT / "paused").exists():
                    accepting = False
                    break
                path = next(pending, None)
                if path is None:
                    break
                seen.add(path)
                guard = RevisionGuard(latest, path, config)
                remaining -= 1
                active[workers.submit(execute, path, worker_config, guard)] = path
            if not active:
                return
            # Even with all slots occupied, process newly obsolete heads.
            done, _ = futures.wait(
                active, timeout=1, return_when=futures.FIRST_COMPLETED
            )
            for future in done:
                path = active.pop(future)
                outcome = future.result()
                if outcome in ("ci_deferred", "fetch_deferred"):
                    deferred_on[path] = latest.snapshot
                    remaining += 1
                elif outcome == "validation_deferred":
                    # Unlike CI grace, a malformed answer consumed a slot.
                    deferred_on[path] = latest.snapshot
                elif outcome == "waiting":
                    accepting = False


TOOLS = ("git", "gh", "gitleaks")


def launcher_path():
    """Keep absolute tool directories, preserving login shell precedence."""
    dirs = list(
        dict.fromkeys(
            d.rstrip("/") or "/" for d in os.get_exec_path() if os.path.isabs(d)
        )
    )
    search = os.pathsep.join(dirs)
    tools = (*TOOLS, *r.PROVIDERS, "node", "systemctl")
    keep = {
        os.path.dirname(path)
        for name in tools
        if (path := shutil.which(name, path=search))
    }
    return os.pathsep.join(
        dict.fromkeys(
            [d for d in dirs if d in keep] + ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        )
    )


def dependencies(providers, path):
    selected = dict.fromkeys(p.partition(":")[0] for p in providers)
    return {name: shutil.which(name, path=path) for name in (*TOOLS, *selected)}


def diagnostics(providers, *, offline=False, strict=False):
    tools = dependencies(
        providers, launcher_path() if offline else os.environ.get("PATH", "")
    )
    ready = all(tools.values())
    for name, path in tools.items():
        print(name, path or "missing")
    if not ready:
        print(
            "Install missing tools in an absolute directory on PATH. To refresh an existing"
            " launcher from the login shell, run python3 -I ~/.local/share/pr-supervisor/supervisor.py setup."
        )
    if not offline:
        with tempfile.TemporaryDirectory() as tmp:
            for provider in r.PROVIDERS:
                if strict and provider not in tools:
                    continue
                detected = (not strict or bool(tools[provider])) and r.auth(
                    provider, tmp
                )
                print(provider, "login detected" if detected else "unconfirmed")
                if provider in tools and not detected:
                    print(
                        "Verify the selected subscription login with the provider CLI."
                    )
                    ready = False
    if not ready and (offline or strict):
        raise SystemExit(1)


def setup(paths):
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    (ROOT / "jobs").mkdir(mode=0o700, exist_ok=True)
    config = (
        load(CONFIG)
        if CONFIG.exists()
        else dict(
            repos={},
            slugs={},
            providers=["codex"],
            reserve=0.10,
            post_findings=False,
            notify=False,
        )
    )
    for path in paths:
        path = Path(path).expanduser().resolve()
        slug = origin(path)
        name = slug.split("/")[1]
        if name in config["repos"] and config.get("slugs", {}).get(name) != slug:
            raise r.Failure("repository name already registered under another owner")
        config["repos"][name] = str(path)
        config["slugs"][name] = slug
    if not config["repos"]:
        raise r.Failure("pass local GitHub clone paths to setup")
    launcher = services.LAUNCHER
    launcher.parent.mkdir(parents=True, exist_ok=True)
    if launcher.exists() and "# CuttleCouncil" not in launcher.read_text():
        raise r.Failure("launcher exists")
    for file in updates.RUNTIME:
        src = Path(__file__).resolve().with_name(file)
        if src != ROOT / file:
            staging = ROOT / (file + ".new")
            shutil.copyfile(src, staging)
            staging.replace(ROOT / file)
    save(CONFIG, config)
    search = launcher_path()
    args = [sys.executable, "-I", str(ROOT / "supervisor.py")]
    launcher.write_text(
        f'#!/bin/sh\n# CuttleCouncil\nexport PATH={shlex.quote(search)}\nexec {shlex.join(args)} "$@"\n'
    )
    launcher.chmod(0o700)
    print(launcher, CONFIG)
    missing = [k for k, v in dependencies(config["providers"], search).items() if not v]
    if missing:
        print("Setup saved. Missing:", ", ".join(missing))
        print("Select your providers, install missing tools, then check cuttlecouncil preflight.")


def matches_revision(pr, slug, author, number, sha):
    return (
        bool(author)
        and pr["state"] == "open"
        and pr["draft"] is False
        and pr["number"] == number
        and pr["user"]["login"] == author
        and pr["base"]["repo"]["full_name"] == slug
        and pr["head"]["repo"]["full_name"] == slug
        and pr["head"]["sha"] == sha
        and re.fullmatch("[0-9a-f]{40}", pr["base"]["sha"])
    )


def clear_provider_holds(state, target=None):
    """Clear stale quota/cooldown holds so the next measure() rechecks live state.

    Matches exact selection (e.g. 'claude:opus') or provider family ('claude').
    Preserves score, latency, last_success, and blocked_reviews history.
    """
    cleared = []
    for name, entry in state.items():
        if not isinstance(entry, dict):
            continue
        if target and name != target and name.partition(":")[0] != target:
            continue
        changed = False
        for key in ("until", "reason", "limit", "last_quota"):
            if key in entry:
                entry.pop(key, None)
                changed = True
        if changed:
            cleared.append(name)
    return cleared


def diagnose(config, number, sha):
    """Bounded, read-only evidence for a copied handoff. No provider or job writes."""
    if not re.fullmatch("[1-9][0-9]{0,11}", number) or not re.fullmatch(
        "[0-9a-f]{40}", sha
    ):
        return dict(action="stop", reason="Invalid revision")
    number = int(number)
    matches = [
        (repo, path)
        for repo in config["repos"]
        if (path := jobfile(repo, dict(number=number, headRefOid=sha))).is_file()
    ]
    if len(matches) != 1:
        return dict(action="stop", reason="Missing or ambiguous job")
    repo, path = matches[0]
    job = load(path)
    if (
        job.get("kind") != "review"
        or job.get("repo") != repo
        or job.get("number") != number
        or job.get("head") != sha
    ):
        return dict(action="stop", reason="Job identity mismatch")
    slug = config["slugs"][repo]
    endpoint = f"repos/{slug}/pulls/{number}"
    author = publish.api("user")["login"]
    pr = publish.api(endpoint)
    if not matches_revision(pr, slug, author, number, sha):
        return dict(action="stop", reason="PR changed or no longer eligible")
    status = job["status"]
    if status not in (
        "inspection_required",
        "security_hold",
        "interrupted",
        "incomplete",
        "posted",
    ):
        return dict(action="stop", reason="Refresh the job in CuttleCouncil")
    data = dict(action="stop", number=number, head=sha, status=status)
    if status == "inspection_required":
        directory = config["repos"][repo]
        if pr["base"]["sha"] != job["base"] or origin(directory) != slug:
            return dict(action="stop", reason="Base or origin changed")
        base = r.git("merge-base", job["base"], sha, cwd=directory).decode().strip()
        if base != job["merge_base"]:
            return dict(action="stop", reason="Merge base changed")
        try:
            paths, _ = r.read_patch(base, sha, repo=directory)
            flagged = r.source_paths(paths)
        except r.SecurityHold:
            data.update(reason="Source checks blocked. Keep withheld.")
        else:
            if not flagged or flagged != job["security"]["paths"]:
                return dict(action="stop", reason="Flagged paths changed")
            data.update(
                action="automatic_rescan",
                flagged_paths=len(flagged),
                scan="Committed versions where present and patch passed Gitleaks",
                reason="Legacy filename hold. The next eligible batch repeats all scans automatically.",
            )
    elif dashboard.document_hold(job):
        data.update(reason="Markdown filename eligible for full rescan", retry_option=True)
    elif status == "security_hold":
        data.update(reason="Hard hold. Keep withheld and inspect locally.")
    elif status in ("incomplete", "interrupted"):
        data.update(
            reason=dashboard.failure_label(job), retry_option=dashboard.can_retry(job)
        )
    pages = publish.api(endpoint + "/reviews?per_page=100", paginate=True)
    receipt = publish.receipt(pages, author, sha)
    data["receipt"] = bool(receipt)
    if receipt:
        if (
            status == "posted"
            and job.get("findings")
            and job.get("url")
            and receipt.get("html_url") == job["url"]
            and type(receipt.get("id")) is int
            and "security" not in job
        ):
            data.update(action="repair", repository=slug, review_id=receipt["id"])
        else:
            return dict(action="stop", reason="Receipt already present")
    elif status == "posted":
        return dict(action="stop", reason="No matching submitted review")
    current = publish.api(endpoint)
    if (
        not matches_revision(current, slug, author, number, sha)
        or current["base"]["sha"] != pr["base"]["sha"]
        or load(path) != job
    ):
        return dict(action="stop", reason="Revision or job changed during diagnosis")
    return data


def waive_hold(config, job_id, updated, *, restore=False):
    """Close only the local alert. Never release a held patch or edit a job."""
    path = next((p for p in (ROOT / "jobs").glob("*.json") if p.stem == job_id), None)
    if not path:
        return "Unknown job."
    job = load(path)
    repo = job["repo"]
    if (
        not dashboard.can_waive(job)
        or repo not in config["repos"]
        or job_id != f"{repo}-{job['number']}-{job['head']}"
        or str(job["updated"]) != updated
    ):
        return "Job changed or unavailable."
    slug = config["slugs"][repo]
    target = ROOT / "waivers" / path.name
    if restore:
        if not dashboard.waived(ROOT, path, job, slug):
            return "No matching waiver."
        target.unlink(missing_ok=True)
        return "Local alert restored. Review remains withheld."
    # Diagnosis verifies eligibility twice and checks every page for receipts.
    report = diagnose(config, str(job["number"]), job["head"])
    if (
        report.get("status") != "security_hold"
        or report.get("receipt") is not False
        or load(path) != job
        or load(CONFIG) != config
    ):
        return "Unable to verify an unreviewed current hold. Refresh before waiving."
    target.parent.mkdir(mode=0o700, exist_ok=True)
    save(target, dict(fingerprint=dashboard.job_fingerprint(job, slug), time=int(time.time())))
    return "Waived locally. Review remains withheld. No receipt was issued."


def acknowledge(config, job_id, updated, *, restore=False):
    """A local, reversible inbox action. Do not mutate the job or receipt state."""
    path = next((p for p in (ROOT / "jobs").glob("*.json") if p.stem == job_id), None)
    if not path:
        return "Unknown job."
    job = dashboard.project_retry(ROOT, path, load(path), config)
    repo = job["repo"]
    if (
        not dashboard.can_acknowledge(job)
        or repo not in config["repos"]
        or job_id != f"{repo}-{job['number']}-{job['head']}"
        or str(job["updated"]) != updated
    ):
        return "Job changed or unavailable."
    slug = config["slugs"][repo]
    target = ROOT / "acknowledgments" / path.name
    if restore:
        target.unlink(missing_ok=True)
        return "Local acknowledgment removed."
    author = publish.api("user")["login"]
    pr = publish.api(f"repos/{slug}/pulls/{job['number']}")
    if (
        not matches_revision(pr, slug, author, job["number"], job["head"])
        or dashboard.project_retry(ROOT, path, load(path), config) != job
        or load(CONFIG) != config
    ):
        return "Revision or job changed. Refresh before acknowledging."
    target.parent.mkdir(mode=0o700, exist_ok=True)
    save(target, dict(fingerprint=dashboard.job_fingerprint(job, slug)))
    return "Acknowledged locally. Council review remains incomplete."


def retry_target(config, job_id, updated, *, large=False):
    path = next((p for p in (ROOT / "jobs").glob("*.json") if p.stem == job_id), None)
    if not path or (ROOT / "paused").exists():
        return None
    job = load(path)
    repo, number, sha = job["repo"], job["number"], job["head"]
    if (
        repo not in config["repos"]
        or type(number) is not int
        or not re.fullmatch("[0-9a-f]{40}", sha)
        or job_id != f"{repo}-{number}-{sha}"
        or job.get("kind") != "review"
        or str(job["updated"]) != updated
        or not dashboard.can_retry(job)
        or (large and (
            job["status"] != "incomplete"
            or job.get("error") not in ("oversized patch", "large patch exceeds fragment limit")
        ))
    ):
        return None
    return path, job


def save_retry(config, job_id, updated, *, large=False):
    # Never wait for the batch lock or modify a worker's job. Only local writers
    # contend for this short lock, with no CLI or network activity inside it.
    with (ROOT / "retry.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        target = retry_target(config, job_id, updated, large=large)
        if not target:
            return "Job changed, unavailable or paused."
        path, job = target
        request = ROOT / "retry-requests" / path.name
        request.parent.mkdir(mode=0o700, exist_ok=True)
        if request.exists():
            return "Retry already requested. No need to retry again."
        save(
            request,
            dict(
                requested=int(time.time()),
                updated=updated,
                large=large,
                fingerprint=dashboard.retry_fingerprint(job, config, large),
            ),
        )
        return "Retry saved. The supervisor will check eligibility and receipts."


def save_source_approval(path):
    """Queue a revision-bound source approval without waiting for supervisor.lock."""
    with (ROOT / "approval.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        job = load(path)
        if job.get("status") != "inspection_required":
            return None
        request = ROOT / "approval-requests" / path.name
        request.parent.mkdir(mode=0o700, exist_ok=True)
        if request.exists():
            return "Approval already requested. It will be applied after this batch."
        save(
            request,
            dict(
                requested=int(time.time()),
                merge_base=job["merge_base"],
                head=job["head"],
            ),
        )
        return "Approval saved. It will be applied after this batch."


def admit_approvals():
    """Apply queued source approvals strictly matching merge_base and head."""
    for request in sorted((ROOT / "approval-requests").glob("*.json")):
        try:
            pending = load(request)
            path = ROOT / "jobs" / request.name
            if not path.is_file():
                continue
            job = load(path)
            if (
                job.get("status") == "inspection_required"
                and job.get("merge_base") == pending.get("merge_base")
                and job.get("head") == pending.get("head")
            ):
                job["source_approval"] = [job["merge_base"], job["head"]]
                job.pop("error", None)
                job.pop("security", None)
                record(path, job, "queued")
        finally:
            request.unlink(missing_ok=True)


def admit_retries(config, snapshot, *, exclude=()):
    """Only the batch owner admits requests, following fresh discovery."""
    valid, health = snapshot
    for request in sorted((ROOT / "retry-requests").glob("*.json")):
        if (ROOT / "paused").exists():
            break
        if ROOT / "jobs" / request.name in exclude:
            continue
        try:
            pending = load(request)
            large = pending.get("large") is True
            target = retry_target(config, request.stem, pending["updated"], large=large)
            if target:
                path, job = target
                if type(health.get(job["repo"])) is not int:
                    continue
                if path in valid and pending[
                    "fingerprint"
                ] == dashboard.retry_fingerprint(job, config, large):
                    message = verify_retry(config, path, job, large=large)
                    print(request.stem, message, flush=True)
            if not (ROOT / "paused").exists():
                request.unlink(missing_ok=True)
        except (r.Failure, OSError, ValueError, TypeError, KeyError, AttributeError):
            # One unavailable check must not block unrelated work.
            print("Retry verification deferred", flush=True)


def retry_current(config, job_id, updated, *, large=False):
    """Use the fast path when idle and a durable request while busy."""
    with (ROOT / "supervisor.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return save_retry(config, job_id, updated, large=large)
        target = retry_target(config, job_id, updated, large=large)
        if not target:
            return "Job changed, unavailable or paused."
        if (ROOT / "retry-requests" / target[0].name).exists():
            return "Retry already requested. No need to retry again."
        return verify_retry(config, *target, large=large)


def retry_base(config, job):
    """Share exact-head eligibility and receipt checks across retry paths."""
    repo, number, sha = job["repo"], job["number"], job["head"]
    slug = config["slugs"][repo]
    endpoint = f"repos/{slug}/pulls/{number}"
    author = publish.api("user")["login"]
    if not author:
        return None, "Could not verify author."
    pages = publish.api(endpoint + "/reviews?per_page=100", paginate=True)
    if publish.receipt(pages, author, sha):
        return None, "Receipt already posted for this commit."
    pr = publish.api(endpoint)
    if not matches_revision(pr, slug, author, number, sha):
        return None, "This PR is no longer eligible at that commit."
    return pr["base"]["sha"], None


def verify_retry(config, path, job, *, large=False):
    base, reason = retry_base(config, job)
    if reason:
        return reason
    if (ROOT / "paused").exists() or load(path) != job or load(CONFIG) != config:
        return "State changed. Refresh before retrying."
    # Keep per-head budgets, including any spent evidence retry.
    if dashboard.document_hold(job):
        job.pop("security")
    job.update(operator_retry=True, base=base)
    if large:
        job["large_review"] = [base, job["head"]]
    for field in ("live", "error", "retry_after", "poll_deferred"):
        job.pop(field, None)
    record(path, job, "queued")
    return "Queued once for the next eligible poll."


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument(
        "action",
        choices=[
            "setup",
            "preflight",
            "version",
            "policy",
            "update-check",
            "update-install",
            "service",
            "dashboard",
            "snapshot",
            "waybar",
            "posting",
            "receipts",
            "classifier",
            "ci-wait",
            "incremental",
            "drain",
            "plan",
            "result",
            "tick",
            "seed",
            "pause",
            "resume",
            "evaluate",
            "status",
            "queue",
            "latest",
            "retry",
            "retry-current",
            "retry-large",
            "acknowledge",
            "waive-hold",
            "restore-hold",
            "restore-attention",
            "diagnose",
            "inspect",
            "approve-source",
            "show",
            "providers",
            "feedback",
            "doctor",
            "quota",
            "recheck",
        ],
    )
    p.add_argument("values", nargs="*")
    p.add_argument("--strict", action="store_true", help="fail doctor for missing selected tools or unconfirmed provider logins")
    args = p.parse_args()
    action = args.action
    if args.strict and action != "doctor":
        p.error("--strict applies only to doctor")
    if action == "preflight":
        providers = args.values or (load(CONFIG)["providers"] if CONFIG.exists() else ["codex"])
        if not providers or not all(r.valid_provider(x) for x in providers):
            p.error("preflight [codex] [claude] [agy]")
        diagnostics(providers, offline=True)
        return
    if action == "evaluate":
        import evaluation

        print(json.dumps(evaluation.command(ROOT, args.values), indent=2))
        return
    if action == "version":
        print(updates.VERSION)
        return
    if action == "policy":
        import comparison

        if not CONFIG.is_file():
            p.error("set up a local installation first")
        print(json.dumps(comparison.command(ROOT, args.values), indent=2))
        return
    if action == "update-check":
        print(json.dumps(updates.latest()))
        return
    if action == "update-install":
        if len(args.values) != 3 or args.values[-1] != "confirm":
            p.error("update-install TAG SHA confirm")
        print(updates.install(ROOT, *args.values[:2]))
        return
    if action == "setup":
        ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (ROOT / "supervisor.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            setup(args.values)
        return
    if not CONFIG.exists():
        p.error("check python3 -I supervisor.py preflight then run python3 -I supervisor.py setup PATH_TO_CLONE")
    config = load(CONFIG)
    if not all(
        SLUG.fullmatch(config.get("slugs", {}).get(name, ""))
        and config["slugs"][name].split("/")[1] == name
        for name in config["repos"]
    ):
        p.error("invalid GitHub repository configuration")
    if (
        not config["providers"]
        or not all(r.valid_provider(x) for x in config["providers"])
        or not 0 < config.get("reserve", 0) < 1
    ):

        p.error("invalid reviewer configuration")
    if action in ("dashboard", "snapshot", "waybar"):
        data = dashboard.snapshot(ROOT, config, priority=queue_priority, scheduler=schedule)
        if action == "dashboard" and args.values == ["html"]:
            import workstation

            print(workstation.html(data))
            return
        print(
            dashboard.render(data)
            if action == "dashboard"
            else json.dumps(dashboard.waybar(data) if action == "waybar" else data)
        )
    elif action == "classifier":
        mode = "jev" if config.get("planner") == "jev" else "off"
        if args.values[:1] == ["shadow"]:
            if len(args.values) > 2 or (
                len(args.values) == 2
                and not re.fullmatch("[1-9][0-9]{0,2}", args.values[1])
            ):
                p.error("classifier shadow [1-999]")
            limit = int(args.values[1]) if len(args.values) == 2 else 100
            os.environ["GIT_NO_LAZY_FETCH"] = "1"
            summary = replanning.report(ROOT, config, limit, verified_panel)
            print(json.dumps(summary, indent=2))
            return
        if args.values == ["report"]:
            print(
                json.dumps(
                    dict(
                        mode=mode,
                        planner="jev" if mode == "jev" else "heuristic",
                        jev_calibration=system_one.configured_report(ROOT, config),
                    ),
                    indent=2,
                )
            )
            return
        if args.values:
            if args.values != ["off"]:
                p.error("classifier [off|report|shadow [N]]")
            if mode == "jev" or config.get("classifier") != "off":
                if mode == "jev":
                    config["planner"] = "heuristic"
                    mode = "off"
                config.update(classifier="off", classifier_since=time.time())
                save(CONFIG, config)
        print("Classifier", mode)
    elif action == "diagnose":
        if len(args.values) != 2:
            p.error("diagnose PR_NUMBER FULL_HEAD_SHA")
        os.environ["GIT_NO_LAZY_FETCH"] = "1"
        try:
            report = diagnose(config, *args.values)
        except (r.Failure, OSError, ValueError, TypeError, KeyError, AttributeError):
            report = dict(action="stop", reason="GitHub or local checks unavailable")
        print(json.dumps(report, indent=2))
    elif action in ("waive-hold", "restore-hold"):
        if len(args.values) != 3 or args.values[-1] != "confirm":
            p.error(f"{action} JOB_ID UPDATED confirm")
        print(waive_hold(config, *args.values[:2], restore=action == "restore-hold"))
    elif action in ("acknowledge", "restore-attention"):
        if len(args.values) != 3 or args.values[-1] != "confirm":
            p.error(f"{action} JOB_ID UPDATED confirm")
        print(acknowledge(config, *args.values[:2], restore=action == "restore-attention"))
    elif action in ("retry-current", "retry-large"):
        if len(args.values) != 3 or args.values[-1] != "confirm":
            p.error(f"{action} JOB_ID UPDATED confirm")
        print(retry_current(config, *args.values[:2], large=action == "retry-large"))
    elif action == "feedback":
        import judgments
        import outcomes

        if len(args.values) == 4 and args.values[0] == "review":
            result_data = judgments.reviewer_feedback(ROOT, config["repos"], *args.values[1:])
        elif args.values == ["severity"]:
            result_data = outcomes.severity_benchmark(ROOT, config, judgments.records(ROOT))
        elif args.values == ["trends"]:
            result_data = outcomes.report(ROOT, config)
        elif len(args.values) == 5 and args.values[0] == "signal":
            result_data = outcomes.signal(ROOT, config, *args.values[1:])
        elif len(args.values) >= 2 and args.values[0] == "repair":
            result_data = judgments.repair(
                ROOT, args.values[1], sys.stdin.buffer.read(2049), config["repos"],
                codes=args.values[2:],
            )
        else:
            result_data = judgments.command(ROOT, args.values)
        print(json.dumps(result_data, indent=2))
    elif action == "service":
        services.install(ROOT)
    elif action == "drain":
        # A scheduling switch, like pause. Keep existing retry fingerprints valid.
        if args.values == ["on"]:
            (ROOT / "drain").touch(mode=0o600)
        elif args.values == ["off"]:
            (ROOT / "drain").unlink(missing_ok=True)
        else:
            p.error("use drain on or drain off")
    elif action in ("posting", "receipts", "ci-wait", "incremental"):
        if args.values not in (["on"], ["off"]):
            p.error(f"use {action} on or {action} off")
        key = {
            "posting": "post_findings",
            "receipts": "receipts",
            "ci-wait": "ci_wait",
            "incremental": "incremental",
        }[action]
        config[key] = args.values == ["on"]
        save(CONFIG, config)
    elif action in ("plan", "result"):
        if (
            len(args.values) != 2
            or args.values[0] not in config["repos"]
            or not args.values[1].isdigit()
        ):
            p.error(f"{action} REPO_NAME PR_NUMBER")
        repo, number = args.values
        if action == "result":
            print(json.dumps(result(config, repo, int(number)), indent=2))
            return
        pr = next(
            (pr for pr in prs(config["slugs"][repo]) if pr["number"] == int(number)),
            None,
        )
        if not pr:
            p.error("no eligible open PR found")
        job = dict(
            repo=repo, number=int(number), head=pr["headRefOid"], base=pr["baseRefOid"]
        )
        base, plan = inspect_pr(repo, job, config, preview=True)
        job.update(merge_base=base, plan=plan, policy=followup.policy(config, repo))
        if followup.broad(plan):
            job["focus"] = r.plan(base, job["head"], repo=config["repos"][repo])
        paths, raw = r.read_patch(base, job["head"], repo=config["repos"][repo])
        preview, selected = followup.select(ROOT, config, job, paths, raw, preview=True)
        preview.update(
            enabled=config.get("incremental", False),
            full_chunks=len(r.number_patch(raw.decode())),
            preview_chunks=len(r.number_patch(selected.decode())),
        )
        print(json.dumps(dict(plan, follow_up_preview=preview), indent=2))
    elif action in ("quota", "recheck"):
        state = load(ROOT / "routing.json") if (ROOT / "routing.json").exists() else {}
        recheck = action == "recheck" or "recheck" in args.values
        if recheck:
            target = next((v for v in args.values if v != "recheck"), None)
            cleared = clear_provider_holds(state, target)
            if cleared:
                save(ROOT / "routing.json", state)
        with tempfile.TemporaryDirectory() as cwd:
            signals = routing.measure(config, state, cwd)
            save(ROOT / "quota.json", dict(time=time.time(), providers=signals))
            for name, sig in signals.items():
                pct = f"{sig['remaining']:.1%}" if "remaining" in sig else ""
                print(
                    name,
                    pct,
                    sig["reason"],
                    time.ctime(sig["until"]) if "until" in sig else "",
                )
    elif action == "doctor":
        if args.values:
            p.error("doctor [--strict]")
        diagnostics(config["providers"], strict=args.strict)
    elif action == "providers":
        if not args.values or not all(r.valid_provider(x) for x in args.values):
            p.error("choose codex, claude, agy or a list of those providers")
        config["providers"] = [
            next((x for x in DEFAULTS if x.split(":")[0] == name), name)
            for name in args.values
        ]
        if len(set(x.split(":")[0] for x in config["providers"])) != len(args.values):
            p.error("choose at most one model per provider")
        save(CONFIG, config)
    elif action == "pause":
        (ROOT / "paused").touch()
    elif action == "resume":
        (ROOT / "paused").unlink(missing_ok=True)
    elif action in ("tick", "seed"):
        tick(config, action == "seed")
    else:
        jobs = sorted(
            (ROOT / "jobs").glob("*.json"),
            key=lambda x: x.stat().st_mtime_ns,
            reverse=True,
        )
        if action == "status":
            print(
                "paused" if (ROOT / "paused").exists() else "enabled",
                config["providers"],
                "reserve",
                f"{config['reserve']:.0%}",
                "GitHub findings",
                config.get("post_findings", False),
                "wait for CI",
                config.get("ci_wait", False),
                "incremental",
                config.get("incremental", False),
                "drain",
                (ROOT / "drain").is_file(),
                "clean receipts",
                bool(config.get("receipts") and config.get("post_findings")),
            )
            if (ROOT / "health.json").exists():
                health = load(ROOT / "health.json")
                print("Last poll", time.ctime(health["time"]), health["eligible"])
            day = time.strftime("%Y-%m-%d", time.gmtime())
            ledger = ROOT / (day + ".attempts")
            print(
                "Attempts today (UTC)",
                len(ledger.read_text().splitlines()) if ledger.exists() else 0,
            )
            for path in jobs[:30]:
                print(dashboard.project_retry(ROOT, path, load(path), config)["status"], path.stem)
            return
        if action == "queue":
            priorities = dashboard.read(ROOT / "health.json").get("priorities", {})
            now = time.time()
            rows = []
            for path in jobs:
                job = load(path)
                if job.get("status") != "queued":
                    continue
                plan = job.get("plan") or {}
                ci = plan.get("ci") or {}
                hint = priorities.get(path.name, {})
                lines = hint.get("lines", plan.get("changed_lines"))
                files = hint.get("files", plan.get("files"))
                failed = ci.get("failed")
                pending = ci.get("pending")
                checks = ci.get("checks")
                rows.append(
                    (
                        queue_priority(job, hint, now),
                        str(job.get("repo", "")),
                        int(job.get("number", 0)),
                        (job.get("head") or "")[:8],
                        plan.get("depth") or "unplanned",
                        files,
                        lines,
                        checks,
                        failed,
                        pending,
                    )
                )
            rows.sort()
            print(f"{len(rows)} queued")
            for (
                _,
                repo,
                number,
                head8,
                depth,
                files,
                lines,
                checks,
                failed,
                pending,
            ) in rows:
                size = (
                    f"{files}f/{lines}L"
                    if type(files) is int and type(lines) is int
                    else "unplanned"
                )
                ci_text = (
                    f"ci={checks}/fail={failed}/pend={pending}"
                    if checks is not None
                    else "ci=unknown"
                )
                print(f"{repo} #{number} ({head8}) {depth} {size} {ci_text}")
            return
        if action != "latest":
            jobs = [j for j in jobs if args.values and j.stem == args.values[0]]
        else:
            jobs = [
                j
                for j in jobs
                if load(j)["status"] not in ("baseline", "queued", "superseded")
            ]
        if not jobs:
            p.error("no matching job")
        job = load(jobs[0])
        if action == "inspect":
            print(
                json.dumps(
                    dict(
                        status=job["status"],
                        head=job["head"],
                        security=job.get("security"),
                        reason=(
                            job.get("error")
                            if job["status"] in ("security_hold", "inspection_required")
                            else None
                        ),
                    ),
                    indent=2,
                )
            )
        elif action == "approve-source":
            with (ROOT / "supervisor.lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    message = save_source_approval(jobs[0])
                    if message is None:
                        p.error("only a scanned source inspection can be approved")
                    print(message)
                    return
                job = load(jobs[0])
                if job["status"] != "inspection_required":
                    p.error("only a scanned source inspection can be approved")
                job["source_approval"] = [job["merge_base"], job["head"]]
                job.pop("error", None)
                job.pop("security", None)
                record(jobs[0], job, "queued")
        elif action == "retry":
            if job["status"] == "running":
                p.error("already running")
            job.pop("error", None)
            job.pop("results", None)
            job.pop("large_review", None)
            job.pop("security", None)
            job.pop("source_approval", None)
            job.pop("post_attempts", None)
            job.pop("retry_after", None)
            record(jobs[0], job, "queued")
        else:
            for k, v in job.items():
                if k == "results":
                    for name, output in v.items():
                        print(name, r.clean(output))
                else:
                    print(k, v)


if __name__ == "__main__":
    try:
        main()
    except (r.Failure, OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"CuttleCouncil: {exc}")
