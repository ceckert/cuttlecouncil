"""Local, derived pass measurements. Never write judgments or train on them."""

from collections import Counter, defaultdict
import json
import re
import subprocess
import time

import audits
import evaluation
import families
import forecasts
import judgments as j
import late_coverage

FILE = "automatic-audits.json"
WEEK = 7 * 86400
ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError)


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate JSON field")
    return dict(pairs)


def git_reader(repo):
    """Read committed metadata locally without checkout, hooks or lazy fetching."""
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

    return git


def pin_contract(repo, base, head, *, independent=False):
    """Check only an existing JSON pin and the corresponding gitlink."""
    git = git_reader(repo)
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
        if not isinstance(obj, dict):
            return None
        pin = obj.pop(key, None)
        if not isinstance(pin, str) or not j.SHA.fullmatch(pin):
            return None
        mismatch = pin != link
        if mismatch and (not independent or not rest):
            return None
        rest.append(json.dumps(obj, sort_keys=True, allow_nan=False))
    if rest[0] == rest[1]:
        # Cache only digests of the exact refuted claims, never project paths.
        claims = [
            audits.fingerprint([path, f"{key} {phrase} the {name} gitlink{end}"])
            for phrase in ("does not match", "differs from")
            for end in ("", ".")
        ]
        return (mismatch, claims) if independent else claims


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
            try:
                if eligible(job, held):
                    rows.update(state.get(binding(job, decisions), {}))
            except ERRORS:
                # Legacy records without pass metadata cannot supply grades.
                continue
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
        if state.get("holdout"):
            result["holdout"] = {k: state["holdout"][k] for k in families.METRICS}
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


DAY = 86400
PHASES = ("queue", "ci", "review")
DURATIONS = ("median", "p90", *(phase + "_p90" for phase in PHASES))
FIELDS = (
    "reviews",
    "excluded",
    "prs",
    "repaired",
    "calls",
    "metered",
    "timed",
    *DURATIONS,
    *(phase + "_n" for phase in PHASES),
    "planned",
    "high",
    "code",
    "covered",
    "repeats",
    "repeat_calls",
    "repeat_metered",
    "repeat_repairs",
    "caught",
    "missed",
    "clean",
    "false_alerts",
    "passes",
    "targeted",
    "zero_hit",
    "refocused",
    "ci_fast",
    "ci_seconds",
    "partial",
    "late_full",
    "late_partial",
    "line_hits",
    "line_total",
)


class Evidence:
    """Two 72-hour windows. The newest 24h are still collecting repair evidence."""

    def __init__(self, now):
        self.end = int(now // 3600) * 3600 - DAY
        self.first = {}
        self.counts = defaultdict(Counter)
        self.times = defaultdict(list)

    def observe(self, job, runs, decisions, late=None):
        age = self.end - job["updated"]
        if not 0 < age <= 6 * DAY:
            return None
        repo = job["repo"]
        period = "current" if age <= 3 * DAY else "previous"
        key = repo, period
        c = self.counts[key]
        if not runs:
            c["excluded"] += 1
            return None
        plan = job.get("plan") or {}
        depth = plan.get("depth")
        timing = evaluation.timing_summary([job])
        calls = (job.get("calls") or {}).get("reviewer")
        metered = type(calls) is int and calls >= 0
        proof = any(
            repair(row, decisions, job["head"])
            and 0 <= decisions[row["id"]].get("time", 0) - job["updated"] < DAY
            for run in runs
            if run.get("verified") is True
            for row in run["observations"]
        )
        family = (repo, job["number"])
        order = job["updated"], job["head"]
        if family not in self.first or order < self.first[family][0]:
            self.first[family] = order, key, proof, calls if metered else None
        c["reviews"] += 1
        c["with_repair"] += int(proof)
        probes = job.get("test_probes") or []
        c["targeted"] += bool(probes)
        c["zero_hit"] += any(x["measured"] for x in probes)
        c["refocused"] += any(x["repeat"] for x in probes)
        c["passes"] += len(runs)
        c["ci_fast"] += job.get("ci_fast") is True
        if "total" in timing:
            c["ci_seconds"] += round(timing.get("ci", {}).get("median", 0))
            self.times[key].append(timing["total"]["median"])
            for phase in PHASES:
                if phase in timing:
                    self.times[key, phase].append(timing[phase]["median"])
        if metered:
            c["metered"] += 1
            c["calls"] += calls
        if depth in ("high", "medium", "low"):
            c["planned"] += 1
            c["high"] += int(depth == "high")
        if plan.get("code_files"):
            c["code"] += 1
            coverage = (job.get("context") or {}).get("coverage") or {}
            percent = coverage.get("percent")
            if type(percent) in (float, int) and 0 <= percent <= 100:
                c["covered"] += 1
            elif coverage.get("total"):
                c["partial"] += 1
            elif late:
                coverage = late
                c["late_full" if late.get("percent") is not None else "late_partial"] += 1
            c["line_hits"] += coverage.get("covered", 0)
            c["line_total"] += coverage.get("total", 0)
        return c

    def snapshot(self):
        # Each PR contributes to verified yield once across both periods.
        buckets = {k: v.copy() for k, v in self.counts.items()}
        for _, key, proof, calls in self.first.values():
            c = buckets[key]
            c["prs"] += 1
            c["repaired"] += int(proof)
            if calls is not None:
                c["first_metered"] += 1
                c["first_calls"] += calls
        result = {}
        for key, c in buckets.items():
            repo, period = key
            times = self.times[key]
            c["timed"] = len(times)
            c["median"] = evaluation.median(times) if times else None
            c["p90"] = evaluation.p90(times)
            for phase in PHASES:
                samples = self.times[key, phase]
                c[phase + "_p90"] = evaluation.p90(samples)
                c[phase + "_n"] = len(samples)
            c["repeats"] = c["reviews"] - c["prs"]
            c["repeat_repairs"] = c["with_repair"] - c["repaired"]
            c["repeat_metered"] = c["metered"] - c["first_metered"]
            c["repeat_calls"] = c["calls"] - c["first_calls"]
            result.setdefault(repo, {})[period] = {k: c[k] for k in FIELDS}
        return dict(end=self.end, repositories=result)


TRIAL_FIELDS = (
    "reviews",
    "full",
    "proposed",
    "groups",
    "lost",
    "verified",
    "lost_verified",
    "specialist_only",
    "specialist_verified",
    "paired",
    "all_groups",
    "all_verified",
)


def benchmark(job, decisions):
    """Pair an advance decision with a full uncached repeat on a held family."""
    trial = job.get("specialist_trial") or {}
    if (
        (trial and trial.get("version") != 1)
        or job.get("reuse")
        or job.get("evidence_retry")
        or job["scope"]["mode"] != "full"
        or not eligible(job, set())
        or job["plan"]["classifier"]["backend"] != "jev"
        or not j.SHA.fullmatch(job["replan_shadow"]["baseline"])
        or job["replan_shadow"]["baseline"] == job["head"]
    ):
        return None
    roles = [s["role"] for s in job["plan"]["seats"]]
    omit = trial["omit"] if trial else None
    if (
        len(roles) < 2
        or roles[0] != "correctness"
        or len(set(roles)) != len(roles)
        or (omit is not None and (omit not in roles[1:] or job["chunks"] != 1))
        or type(job["chunks"]) is not int
        or not 1 <= job["chunks"] <= 36
    ):
        return None
    expected = [(n, role) for n in range(1, job["chunks"] + 1) for role in roles]
    runs = [r for _, k, _, r in audits.eligible([job]) if k == "audit"]
    if (
        len(runs) != len(job["passes"])
        or [(r["chunk"], r["role"]) for r in runs] != expected
        or len(job["findings"]) != len(job["defects"])
    ):
        return None
    sources, repaired, contexts = {}, set(), {}
    for run in runs:
        if (
            run["cached"] is not False
            or run["verified"] is not True
            or not j.HEX.fullmatch(run["digest"])
            or not j.HEX.fullmatch(run["context"])
            or contexts.setdefault(run["chunk"], run["context"]) != run["context"]
        ):
            return None
        for row in run["observations"]:
            key = row["id"]
            if key in sources or not j.HEX.fullmatch(key):
                return None
            sources[key] = run["role"], row["evidence"]
            if repair(row, decisions, job["head"]):
                repaired.add(key)
    c = Counter(reviews=1, full=len(runs), proposed=len(runs) - int(omit is not None))
    for group in job["defects"]:
        members = group["observations"]
        if not members:
            return None
        votes = set()
        for key, token in zip(members, group["evidence"], strict=True):
            role, evidence = sources.pop(key)
            if token != evidence:
                return None
            votes.add(role)
        proof = bool(repaired.intersection(members))
        c["groups"] += 1
        c["verified"] += proof
        if "correctness" not in votes:
            c["specialist_only"] += 1
            c["specialist_verified"] += proof
        if votes == {omit}:
            c["lost"] += 1
            c["lost_verified"] += proof
    if sources:
        return None
    # Historical full repeats can measure specialist-only contribution, never
    # the proposed policy. Only prospective decisions count for that comparison.
    history = Counter(
        paired=1,
        all_groups=c["groups"],
        all_verified=c["verified"],
        specialist_only=c["specialist_only"],
        specialist_verified=c["specialist_verified"],
    )
    calls = job["calls"].get("reviewer") if isinstance(job.get("calls"), dict) else None
    seconds = job["seconds"].get("review") if isinstance(job.get("seconds"), dict) else None
    if (
        type(calls) is int and len(runs) <= calls < 2**31
        and type(seconds) is int and 0 < seconds <= DAY
    ):
        history.update(costed=1, calls=calls, seconds=seconds, costed_verified=c["verified"])
    c.update({key: value for key, value in history.items() if key not in c})
    return c if trial else history


START = "adaptive-v6-start.json"


CI_START = "ci-coverage-start.json"


def activation(root, name=START):
    """Persist once, independently of the disposable automatic grades cache."""
    path = root / name
    if not path.exists():
        audits.store(root, int(time.time()), name)
    if path.is_symlink():
        raise ValueError("unexpected rollout symlink")
    stamp = json.loads(path.read_text())
    if type(stamp) is not int or not 0 < stamp <= time.time():
        raise ValueError("invalid rollout time")
    return stamp


def comparison(data, config):
    result = []
    for name in sorted(config["slugs"]):
        if not evaluation.TOKEN.fullmatch(name):
            continue
        periods = data["repositories"].get(name, {})
        pair = {}
        for key in ("previous", "current"):
            raw = periods.get(key, {})
            c = {k: raw.get(k, None if k in DURATIONS else 0) for k in FIELDS}
            for field, value in c.items():
                if field in DURATIONS and (value is None or evaluation.duration(value)):
                    continue
                if type(value) is not int or not 0 <= value < 2**53:
                    raise ValueError(field)
            if not c["repaired"] <= c["prs"] <= c["reviews"]:
                raise ValueError("invalid denominator")
            c["yield_rate"] = evaluation.ratio(c["repaired"], c["prs"])
            c["interval"] = evaluation.interval(c["repaired"], c["prs"])
            pair[key] = c
        before, after = pair["previous"], pair["current"]
        direction = "insufficient"
        if min(before["prs"], after["prs"]) >= 20:
            lo, hi = before["interval"]
            lower, upper = after["interval"]
            direction = (
                "higher" if lower > hi else "lower" if upper < lo else "inconclusive"
            )
        result.append(dict(repo=name, direction=direction, **pair))
    return result


def evidence(root, config=None):
    """Expose only known numeric fields and registered local repository names."""
    try:
        if config is None:
            config = json.loads((root / "settings.json").read_text())
        cache = load(root)
        data = cache["evidence"]
        end = data["end"]
        if type(end) is not int or not 0 < end <= time.time():
            return None
        result = dict(end=end, repositories=comparison(data, config))
        for field in ("rollout", "ci_rollout"):
            rollout = cache.get(field)
            if not rollout:
                continue
            start, through = rollout["start"], rollout["through"]
            if not (
                type(start) is type(through) is int
                and 0 < start <= through <= time.time()
            ):
                return None
            rows = comparison(rollout, config)
            for row in rows:
                if through < start + 4 * DAY:
                    row["direction"] = "collecting"
                    row["current"].update(yield_rate=None, interval=None)
                if field == "ci_rollout":
                    continue
                raw = cache["trials"].get(row["repo"], {})
                counts = {k: raw.get(k, 0) for k in TRIAL_FIELDS}
                if any(
                    type(x) is not int or not 0 <= x < 2**53 for x in counts.values()
                ):
                    return None
                row["trial"] = counts
            result[field] = dict(start=start, through=through, repositories=rows)
        return result
    except ERRORS:
        return None


def refresh(root, batch):
    """Rebuild disposable grades. Bound new Git work and reuse immutable pin checks."""
    now = time.time()
    config = root / "settings.json"
    settings = json.loads(config.read_text()) if config.exists() else {}
    repos = settings.get("repos", {})
    late = late_coverage.load(root)
    old = load(root)
    held, events = families.held(root), j.history(root)
    decisions = j.latest(events)
    heads = {item["head"] for item in batch["items"]} if batch else set()
    current, previous = Counter(), Counter()
    trend = Evidence(now)
    start = activation(root)
    rollout = old.get("rollout") or {}
    fixed = Evidence(now)
    fixed.end = start + 3 * DAY
    frozen = (
        rollout.get("start") == start and rollout.get("through", 0) >= start + 4 * DAY
    )
    ci_start = activation(root, CI_START)
    ci_rollout = old.get("ci_rollout") or {}
    ci_fixed = Evidence(now)
    ci_fixed.end = ci_start + 3 * DAY
    ci_frozen = (
        ci_rollout.get("start") == ci_start
        and ci_rollout.get("through", 0) >= ci_start + 4 * DAY
    )
    study = forecasts.Study(now)
    draws = families.holdout_items(families.load(root))
    selected_heads = {item["head"] for item in draws.values()}
    resolved = {}
    trials = defaultdict(Counter)
    scored = set()
    rows, pins, selected, automatic = {}, {}, [], {}
    remaining = 8
    deadline = time.monotonic() + 2
    seen = set()
    seen_runs = set()
    for job in audits.records(root):
        try:
            if job.get("head") in selected_heads:
                for key, record, run in families.resolve_jobs([job], draws):
                    resolved[key] = (record, run)
            age = now - job.get("updated", 0)
            sampled = job.get("head") in heads
            if sampled:
                study.exclude(job)
                selected.append(job)
            if not sampled and not 0 <= age < 2 * WEEK:
                continue
            if families.family(job) in held:
                study.exclude(job)
                key = job["repo"], job["number"], job["head"]
                if key not in scored and 0 <= age < 2 * WEEK:
                    sample = benchmark(job, decisions)
                    if sample:
                        trials[job["repo"]].update(sample)
                        scored.add(key)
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
            study.observe(job, runs)
            bucket = current if age < WEEK else previous
            if 0 <= age < 2 * WEEK:
                bucket["passes"] += len(runs)
            try:
                recovered = late_coverage.recovered(job, settings, late)
                ci_counts = None
                if (
                    not ci_frozen
                    and 0 <= age
                    and ((job["updated"] >= ci_start) == (job.get("ci_policy") == 1))
                ):
                    ci_counts = ci_fixed.observe(job, runs, decisions, recovered)
                evidence_counts = trend.observe(job, runs, decisions, recovered)
                rollout_counts = None
                if (
                    not frozen
                    and 0 <= age
                    and (
                        (job["updated"] >= start)
                        == (job.get("review_version") == "review-adaptive-v6")
                    )
                ):
                    rollout_counts = fixed.observe(job, runs, decisions)
            except ERRORS:
                evidence_counts = rollout_counts = ci_counts = None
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
                for bucket_counts in (evidence_counts, rollout_counts, ci_counts):
                    if bucket_counts is not None:
                        bucket_counts.update(
                            x["label"].replace("-", "_") for x in grades.values()
                        )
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
    if not ci_frozen:
        ci_rollout = dict(start=ci_start, through=int(now), repositories=ci_fixed.snapshot()["repositories"])
    if not frozen:
        rollout = dict(start=start, through=int(now), repositories=fixed.snapshot()["repositories"])
    state = dict(
        version=1,
        rows=rows,
        rollout=rollout,
        ci_rollout=ci_rollout,
        trials=trials,
        forecasts=study.snapshot(settings, trials, heads),
        pins=pins,
        evidence=trend.snapshot(),
        current=counts(current),
        previous=counts(previous),
        last=old.get("last"),
    )
    if draws:
        state["holdout"], state["controls"] = families.automatic(
            root, draws, resolved, repos, old.get("controls", {}), decisions, refresh=True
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
