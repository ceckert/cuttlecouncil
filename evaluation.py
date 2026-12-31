"""Local scorecards and frozen, paired comparisons. No provider or scheduler calls."""

from collections import Counter, defaultdict
import hashlib
from itertools import islice
import json
import math
from pathlib import Path
import re
from statistics import median

import judgments

TOKEN = re.compile(r"[A-Za-z0-9_.:-]{1,96}")
HEX = re.compile(r"[a-f0-9]{64}")
ROLES = ("correctness", "regression", "resilience")
LEVELS = ("P0", "P1", "P2", "P3")
DELIVERED = ("clear", "posted", "findings")
AUDITS = ("caught", "missed", "clean", "false-alert")
MIN_FAMILIES = 5


def ratio(n, d):
    return n / d if d else None


def interval(n, d):
    """Descriptive 95% Wilson bounds. Repeated pushes may be correlated."""
    if not d:
        return None
    z = 1.96
    center = n + z * z / 2
    delta = z * math.sqrt(n * (1 - n / d) + z * z / 4)
    return [
        max(0, (center - delta) / (d + z * z)),
        min(1, (center + delta) / (d + z * z)),
    ]


def p90(times):
    return sorted(times)[math.ceil(len(times) * 0.9) - 1] if times else None


def duration(value):
    return type(value) in (float, int) and 0 <= value <= 86400


def attempts(jobs):
    seen = set()
    for job in jobs:
        if job.get("status") not in DELIVERED:
            continue
        for run in job.get("passes", []):
            key = run.get("id")
            if (
                run.get("cached")
                or not isinstance(key, str)
                or not HEX.fullmatch(key)
                or key in seen
            ):
                continue
            seen.add(key)
            yield job, run


def timing_summary(done):
    """Phase durations are wall time. Concurrent model seconds overlap review."""
    phases = ("queue", "ci", "fetch", "poll", "retry", "provider", "review", "publish")
    samples = defaultdict(list)
    for job in done:
        seconds = job.get("seconds") or {}
        for key in (*phases, "model"):
            if duration(seconds.get(key)):
                samples[key].append(seconds[key])
        if "review" in seconds and all(duration(seconds.get(k, 0)) for k in phases):
            samples["total"].append(sum(seconds.get(k, 0) for k in phases))
    return {
        key: dict(n=len(values), median=median(values), p90=p90(values))
        for key, values in samples.items()
    }


def report(root, jobs=None, events=None, *, automatic=None):
    jobs = list(judgments.records(root) if jobs is None else jobs)
    events = judgments.history(root) if events is None else events
    if automatic is None:
        import autogrades

        automatic = autogrades.project(root, jobs, events)
    decisions = automatic | judgments.latest(events)
    groups = defaultdict(list)
    jev = defaultdict(Counter)
    verified_fixes = 0
    for job, run in attempts(jobs):
        model = run.get("model")
        provider = run.get("provider", "").split(":")[0]
        role = run.get("role")
        if provider not in ("claude", "codex", "agy") or role not in ROLES:
            continue
        if not isinstance(model, str) or not TOKEN.fullmatch(model):
            model = "unknown"
        plan = job.get("plan") or {}
        is_jev = (plan.get("classifier") or {}).get("backend") == "jev"
        depth = plan.get("depth") if is_jev else None
        groups[model, provider, role].append((run, job.get("head"), depth))

    rows = []
    for (model, provider, role), group in sorted(groups.items()):
        times = []
        grades = Counter()
        levels = defaultdict(Counter)
        audits = Counter()
        for run, head, depth in group:
            audit = judgments.outcome(decisions, run["id"], head)
            bucket = jev[depth] if depth in ("low", "medium", "high") else None
            if bucket is not None:
                bucket["passes"] += 1
                if audit in AUDITS:
                    bucket[audit] += 1
            if duration(run.get("seconds")):
                times.append(run["seconds"])
            if audit in AUDITS:
                audits[audit] += 1
            for item in run.get("observations", []):
                label = judgments.outcome(decisions, item["id"], head)
                if label == "confirmed" and decisions[item["id"]]["source"] == "verified_repro":
                    verified_fixes += 1
                if bucket is not None and label in judgments.LABELS["finding"]:
                    bucket[label] += 1
                grades[label] += 1
                if item.get("severity") in LEVELS:
                    levels[item["severity"]][label] += 1
        correct = grades["confirmed"] + grades["deferred"]
        graded = correct + grades["incorrect"]
        positives = audits["caught"] + audits["missed"]
        severity = {}
        for level, counts in levels.items():
            found = counts["confirmed"] + counts["deferred"]
            n = found + counts["incorrect"]
            severity[level] = dict(graded=n, precision=ratio(found, n))
        rows.append(
            dict(
                model=model,
                provider=provider,
                role=role,
                passes=len(group),
                graded=graded,
                unknown=grades["unknown"],
                duplicates=grades["duplicate"],
                precision=ratio(correct, graded),
                precision_interval=interval(correct, graded),
                audited=sum(audits.values()),
                positives=positives,
                recall=ratio(audits["caught"], positives),
                recall_interval=interval(audits["caught"], positives),
                false_alert_rate=ratio(
                    audits["false-alert"], audits["clean"] + audits["false-alert"]
                ),
                severity=severity,
                unique=None,
                p90=p90(times),
            )
        )
    done = [j for j in jobs if j.get("status") in DELIVERED]
    terminal = done + [j for j in jobs if j.get("status") in ("interrupted", "incomplete")]
    waited = [(j.get("plan") or {}).get("ci") or {} for j in terminal if j.get("ci_deferred")]
    calls = [
        j["calls"] for j in terminal
        if isinstance(j.get("calls"), dict)
        and all(type(j["calls"].get(k)) is int and j["calls"][k] >= 0 for k in ("reviewer", "jev"))
    ]
    completed = sum(len(j.get("reviewers", j.get("passes", []))) for j in done)
    skipped = sum(len(j.get("skipped", [])) for j in done)
    return dict(
        rows=rows,
        verified_fixes=verified_fixes,
        delivered=len(done),
        partial=sum(bool(j.get("skipped")) for j in done),
        ci_grace=dict(
            waited=len(waited),
            failure_or_coverage=sum(
                bool(ci.get("failed")) or ci.get("patch_percent") is not None
                for ci in waited
            ),
        ),
        calls=dict(
            jobs=len(calls),
            reviewer=sum(c["reviewer"] for c in calls) if calls else None,
            jev=sum(c["jev"] for c in calls) if calls else None,
        ),
        skipped_by_role=Counter(
            item["role"] for j in done for item in j.get("skipped", [])
            if isinstance(item, dict) and item.get("role") in ROLES
        ),
        timing=timing_summary(done),
        jev_outcomes=dict(jev),
        planned=completed + skipped,
        completed=completed,
        skipped=skipped,
        failures=len(terminal) - len(done),
        cache_hits=sum(
            bool(p.get("cached")) for j in done for p in j.get("passes", [])
        ),
    )


def seeds(jobs, events):
    """Owner-audited baseline outcomes only. Owners must adjudicate severity and stack IDs."""
    result = []
    labels = {x["id"]: x["label"] for x in events if x.get("source") == "owner"}
    for job, run in attempts(jobs):
        label = labels.get(run["id"])
        model = run.get("model")
        if (
            label not in AUDITS
            or not duration(run.get("seconds"))
            or not isinstance(model, str)
            or not TOKEN.fullmatch(model)
            or run.get("role") not in ROLES
        ):
            continue
        family = hashlib.sha256(
            json.dumps([job["repo"], job["number"]]).encode()
        ).hexdigest()
        result.append(
            dict(
                id=run["id"],
                family=family,
                time=job["updated"],
                role=run["role"],
                severity=None,
                truth=label in ("caught", "missed"),
                baseline_model=model,
                results=[
                    dict(
                        model=model,
                        alert=label in ("caught", "false-alert"),
                        seconds=run["seconds"],
                    )
                ],
            )
        )
    return result


def check(ok):
    if not ok:
        raise ValueError("invalid paired benchmark or cutoff")


def token(value):
    return isinstance(value, str) and TOKEN.fullmatch(value)


def split(cases, cutoff):
    check(type(cutoff) is int and cutoff > 0 and isinstance(cases, list))
    history = defaultdict(set)
    ids = set()
    for case in cases:
        check(
            isinstance(case, dict)
            and all(token(case.get(k)) for k in ("id", "family", "baseline_model"))
        )
        check(
            case["id"] not in ids
            and case.get("role") in ROLES
            and case.get("severity") in LEVELS
        )
        ids.add(case["id"])
        check(
            type(case.get("time")) is int
            and case["time"] > 0
            and type(case.get("truth")) is bool
        )
        history[case["family"]].add(case["time"] < cutoff)
        check(isinstance(case.get("results"), list) and 1 <= len(case["results"]) <= 32)
        models = set()
        for result in case["results"]:
            check(
                isinstance(result, dict)
                and token(result.get("model"))
                and result["model"] not in models
            )
            models.add(result["model"])
            check(
                duration(result.get("seconds"))
                and "alert" in result
                and type(result["alert"]) in (bool, type(None))
            )
        check(case["baseline_model"] in models)
    train, test = [], []
    for case in cases:
        if len(history[case["family"]]) == 1:
            (train if case["time"] < cutoff else test).append(case)
    return train, test


def result_map(case):
    return {r["model"]: r for r in case["results"]}


def select(train):
    """Fit on a fixed roster per role. One error vote per family per severity."""
    choices = {}
    for role in ROLES:
        samples = [c for c in train if c["role"] == role]
        if any(
            len({c["family"] for c in samples if c["truth"] == truth}) < MIN_FAMILIES
            for truth in (True, False)
        ):
            continue
        baseline = samples[0]["baseline_model"]
        if any(c["baseline_model"] != baseline for c in samples):
            continue
        roster = set(result_map(samples[0]))
        for case in samples:
            roster.intersection_update(
                r["model"] for r in case["results"] if r["alert"] is not None
            )
        if baseline not in roster:
            continue

        def loss(model):
            misses = defaultdict(set)
            false_alerts = set()
            times = []
            for case in samples:
                result = result_map(case)[model]
                times.append(result["seconds"])
                if result["alert"] != case["truth"]:
                    if case["truth"]:
                        misses[case["severity"]].add(case["family"])
                    else:
                        false_alerts.add(case["family"])
            return tuple(len(misses[s]) for s in LEVELS) + (
                len(false_alerts),
                p90(times),
                model != baseline,
                model,
            )

        winner = min(roster, key=loss)
        if winner != baseline:
            choices[role] = (baseline, winner)
    return choices


def compare(cases, cutoff):
    train, test = split(cases, cutoff)
    fitted = select(train)
    paired = []
    abstentions = 0
    for case in test:
        role = case["role"]
        if role not in fitted:
            continue
        baseline, candidate = fitted[role]
        outputs = result_map(case)
        if case["baseline_model"] != baseline or any(
            outputs.get(m, {}).get("alert") is None for m in (baseline, candidate)
        ):
            abstentions += 1
            continue
        paired.append(
            dict(
                family=case["family"],
                role=role,
                severity=case["severity"],
                truth=case["truth"],
                baseline=outputs[baseline]["alert"],
                candidate=outputs[candidate]["alert"],
                baseline_seconds=float(outputs[baseline]["seconds"]),
                candidate_seconds=float(outputs[candidate]["seconds"]),
                baseline_model=baseline,
                candidate_model=candidate,
            )
        )
    return train, test, fitted, paired, abstentions


def pairs(cases, cutoff):
    """Strict policy input. Never choose on the holdout or discard hard cases silently."""
    _, _, fitted, paired, missing = compare(cases, cutoff)
    if missing or {p["role"] for p in paired} != set(fitted):
        return []
    return paired


def replay(cases, cutoff):
    train, test, fitted, paired, missing = compare(cases, cutoff)
    rows = []
    for role, models in sorted(fitted.items()):
        group = [p for p in paired if p["role"] == role]
        for side, model in zip(("baseline", "candidate"), models):
            positives = [p for p in group if p["truth"]]
            catches = sum(p[side] for p in positives)
            alerts = sum(p[side] for p in group)
            # Multiple pushes in one family are correlated. Compute separate
            # family-level bounds for detecting every known defect in a family.
            families = {p["family"] for p in positives}
            missed = {p["family"] for p in positives if not p[side]}
            rows.append(
                dict(
                    role=role,
                    model=model,
                    complete_family_interval=interval(
                        len(families - missed), len(families)
                    ),
                    positive_families=len(families),
                    side=side,
                    paired=len(group),
                    recall=ratio(catches, len(positives)),
                    precision=ratio(catches, alerts),
                    false_alerts=alerts - catches,
                    severity={
                        s: sum(not p[side] and p["severity"] == s for p in positives)
                        for s in LEVELS
                    },
                    p90=p90([p[side + "_seconds"] for p in group]),
                )
            )
    return dict(
        train=len(train),
        holdout=len(test),
        crossing_excluded=len(cases) - len(train) - len(test),
        paired=len(paired),
        families=len({p["family"] for p in paired}),
        abstentions=missing,
        additional_catches=sum(
            p["truth"] and not p["baseline"] and p["candidate"] for p in paired
        ),
        lost_catches=sum(
            p["truth"] and p["baseline"] and not p["candidate"] for p in paired
        ),
        rows=rows,
        recommendations={role: models[1] for role, models in fitted.items()},
        fallback_roles=sorted({case["role"] for case in cases} - set(fitted)),
        comparison_only=True,
    )


def command(root, args):
    if args == ["forecasts"]:
        import forecasts

        return forecasts.report(root)
    if args == ["evidence"]:
        import autogrades

        return autogrades.evidence(root)
    if args == ["automatic"]:
        import autogrades

        return autogrades.summary(root)
    if args[:1] == ["families"]:
        import families

        return families.command(root, args[1:])
    if args[:1] == ["sample"]:
        import audits

        return audits.command(root, args[1:])
    if not args or args == ["report"]:
        return report(root)
    if len(args) == 2 and args[0] == "report" and re.fullmatch(r"[1-9][0-9]{0,8}", args[1]):
        terminal = (
            j for j in judgments.records(root)
            if j.get("status") in (*DELIVERED, "interrupted", "incomplete")
        )
        return report(root, islice(terminal, int(args[1])))
    if args == ["seeds"]:
        import families

        held = families.held(root)
        jobs = (job for job in judgments.records(root) if families.family(job) not in held)
        return seeds(jobs, judgments.history(root))
    if len(args) == 3 and args[0] == "replay" and args[2].isdigit():
        path = Path(args[1])
        check(
            path.is_file()
            and not path.is_symlink()
            and path.stat().st_size <= 8_000_000
        )
        return replay(json.loads(path.read_text()), int(args[2]))
    raise ValueError("evaluate report [COUNT] | forecasts | evidence | sample [start COUNT | queue | members | close BATCH] | seeds | replay FILE CUTOFF_UNIX_SECONDS")
