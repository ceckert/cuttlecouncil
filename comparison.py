"""Owner-controlled, versioned benchmarks. Never imported by the scheduler."""

from collections import defaultdict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

RULES = 1
WEEK = 7 * 86400
MIN_FAMILIES = 60


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def screen(rows):
    """Predeclared, conservative gate per role. No loss can be offset by speed."""
    grouped = defaultdict(list)
    for p in rows:
        grouped[p["role"]].append(p)
    reasons, results = [], {}
    if not grouped:
        reasons.append(
            "No complete paired comparison. Check training data and abstentions."
        )
    for role, group in sorted(grouped.items()):
        positive = {p["family"] for p in group if p["truth"]}
        negative = {p["family"] for p in group if not p["truth"]}
        if min(len(positive), len(negative)) < MIN_FAMILIES:
            reasons.append(role + " needs more independent held-out families")
        losses = [p for p in group if p["baseline"] == p["truth"] != p["candidate"]]
        gains = [p for p in group if p["candidate"] == p["truth"] != p["baseline"]]
        if any(p["truth"] and p["severity"] in ("P0", "P1") for p in losses):
            reasons.append(role + " introduces a serious miss")
        if losses:
            reasons.append(role + " regresses on a previously correct case")

        def p90(side):
            times = sorted(p[side + "_seconds"] for p in group)
            return times[(9 * len(times) - 1) // 10]

        if not gains and p90("candidate") >= p90("baseline"):
            reasons.append(role + " has no accuracy or p90 gain")
        results[role] = dict(
            model=group[0]["candidate_model"],
            baseline=group[0]["baseline_model"],
            positive_families=len(positive),
            clean_families=len(negative),
            lost=len(losses),
            gained=len(gains),
            p90=p90("candidate"),
            baseline_p90=p90("baseline"),
        )
    return dict(eligible=not reasons, reasons=reasons, roles=results)


def read_cases(path):
    path = Path(path)
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size <= 8_000_000,
        "expected a bounded regular benchmark file",
    )
    return json.loads(path.read_text())


def load(root):
    file = root / "comparisons.json"
    if not file.exists():
        return dict(version=1, active="rules", candidates={}, events=[])
    book = json.loads(file.read_text())
    require(book["version"] == 1, "unknown policy format")
    return book


def get(book, key):
    row = book["candidates"].get(key)
    require(row and fingerprint(row) == key, "unknown or damaged version")
    return row


def status(book):
    key = book["active"]
    return dict(
        comparison_only=True,
        active=key,
        revision=len(book["events"]),
        roles=get(book, key)["preferences"] if key != "rules" else {},
    )


def apply_baseline(book, cases):
    overrides = status(book)["roles"]
    # Work on copies. A missing model on a future case must invalidate a
    # comparison, never silently substitute some other available model.
    return [
        (
            dict(c, baseline_model=overrides[c["role"]]["model"])
            if c["role"] in overrides
            else c
        )
        for c in cases
    ]


def change(book, args, now):
    head = status(book)
    revision = head["revision"]
    current = head["active"]
    if len(args) == 3 and args[0] == "evaluate" and args[2].isdigit():
        import evaluation

        cases = read_cases(args[1])
        cutoff = int(args[2])
        _, holdout = evaluation.split(cases, cutoff)
        require(
            cutoff <= now and all(c["time"] <= now for c in cases), "future evidence"
        )
        comparison = apply_baseline(book, cases)
        result = screen(evaluation.pairs(comparison, cutoff))
        for role in result["roles"]:
            if not any(
                c["role"] == role and c["time"] >= now - 30 * 86400 for c in holdout
            ):
                result["eligible"] = False
                result["reasons"].append(role + " has no recent holdout cases")
        row = dict(
            preferences={**head["roles"], **result["roles"]},
            evidence=fingerprint(cases),
            cutoff=cutoff,
            rules=RULES,
            base=current,
            revision=revision,
            time=now,
            result=result,
        )
        key = fingerprint(row)
        book["candidates"][key] = row
        return dict(comparison_only=True, id=key, **row)
    require(
        len(args) in (3, 4) and args[-1] == "confirm" and args[-2] == str(revision),
        "confirm the current policy revision",
    )
    if args[0] == "promote" and len(args) == 4:
        target = args[1]
        row = get(book, target)
        require(
            row["rules"] == RULES
            and row["revision"] == revision
            and row["base"] == current,
            "different baseline, evaluate again",
        )
        require(
            row["result"]["eligible"] and 0 <= now - row["time"] <= WEEK,
            "blocked or expired comparison",
        )
    elif args[0] == "rollback" and len(args) == 3:
        require(current != "rules", "already using the original benchmark")
        target = get(book, current)["base"]
    else:
        raise ValueError(
            "expected promote ID REVISION confirm or rollback REVISION confirm"
        )
    book["events"].append(
        dict(time=now, action=args[0], previous=current, active=target)
    )
    book["active"] = target
    return status(book)


def evidence(root, labels):
    """Join explicit owner grades with the exact revision, never future model input."""
    roles = defaultdict(
        lambda: dict(graded=0, confirmed=0, omitted_confirmed=0, audited_misses=0)
    )
    families, seen = set(), set()
    compared = 0
    for path in (root / "shadow").glob("*.json"):
        file = root / "jobs" / path.name
        if not file.is_file():
            continue
        row = json.loads(path.read_text())
        job = json.loads(file.read_text())
        if (
            row.get("status") != "predicted"
            or job.get("status") not in ("clear", "posted", "findings")
            or row.get("head") != job["head"]
            or row.get("base") != job["base"]
            or row["time"] < job["updated"]
        ):
            continue
        compared += 1
        families.add((job["repo"], job["number"]))
        proposed = {r for g in row["prediction"]["groups"] for r in g["roles"]}
        for attempt in job.get("passes", []):
            if attempt.get("cached") or attempt["id"] in seen:
                continue
            seen.add(attempt["id"])
            role = attempt["role"]
            metrics = roles[role]
            if labels.get(attempt["id"]) == "missed":
                metrics["audited_misses"] += 1
            for item in attempt["observations"]:
                grade = labels.get(item["id"])
                if grade not in ("confirmed", "deferred", "incorrect"):
                    continue
                metrics["graded"] += 1
                if grade != "incorrect":
                    metrics["confirmed"] += 1
                    metrics["omitted_confirmed"] += role not in proposed
    return dict(
        comparison_only=True, revisions=compared, prs=len(families), roles=dict(roles)
    )


def cohorts(root):
    """Score independent passes by revision characteristics, never by private paths."""
    import evaluation
    import judgments

    groups = defaultdict(list)
    events = judgments.history(root)
    for job in judgments.records(root):
        if job.get("status") not in evaluation.DELIVERED or not job.get("passes"):
            continue
        # Roles and chunks have no exact group mapping yet. Mixed revisions
        # get their own bucket instead of crediting every component.
        languages = {
            g.get("language") for g in job.get("context", {}).get("groups", [])
        }
        languages &= {"go", "terraform", "typescript", "other"}
        lang = (
            next(iter(languages))
            if len(languages) == 1
            else ("mixed" if languages else "unknown")
        )
        risk = set(job.get("plan", {}).get("reasons", [])) & {
            "access control",
            "persistent state",
            "concurrency",
            "delivery",
        }
        risk = (
            next(iter(risk))
            if len(risk) == 1
            else ("mixed" if risk else "unclassified")
        )
        groups[lang, risk].append(job)
    return [
        dict(
            language=lang,
            risk=risk,
            revisions=len(jobs),
            prs=len({(j["repo"], j["number"]) for j in jobs}),
            scores=evaluation.report(root, jobs, events)["rows"],
        )
        for (lang, risk), jobs in sorted(groups.items())
    ]


def command(root, args):
    if args == ["cohorts"]:
        return cohorts(root)
    if args == ["evidence"]:
        import judgments

        return evidence(
            root,
            {
                key: event["label"]
                for key, event in judgments.latest(judgments.history(root)).items()
            },
        )
    if not args or args == ["status"]:
        return status(load(root))
    if args == ["history"]:
        return load(root)
    with (root / "comparisons.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        book = load(root)
        result = change(book, args, int(time.time()))
        with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as temp:
            json.dump(book, temp, indent=2)
            temp.flush()
            os.fsync(temp.fileno())
        Path(temp.name).replace(root / "comparisons.json")
        return result
