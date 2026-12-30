"""Frozen local samples. Never draw from the grade-sorted inbox."""

from collections import Counter, defaultdict
import fcntl
import hashlib
from itertools import chain, islice, zip_longest
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import time

import evaluation as ev
import judgments as j

ACTIVE = "audit-sample.json"
KINDS = ("finding", "audit")


def load(root):
    path = root / ACTIVE
    if path.is_symlink():
        raise ValueError("unexpected audit sample symlink")
    if not path.exists():
        return None
    batch = json.loads(path.read_text())
    if (
        not isinstance(batch, dict)
        or batch.get("version") != 1
        or not isinstance(batch.get("batch"), str)
        or not re.fullmatch("[0-9a-f]{32}", batch["batch"])
        or not isinstance(batch.get("population"), dict)
        or set(batch["population"]) != set(KINDS)
        or any(type(n) is not int or n < 0 for n in batch["population"].values())
        or not isinstance(batch.get("items"), list)
        or type(batch.get("cross_chunk", False)) is not bool
        or (
            batch.get("cross_chunk")
            and (type(batch.get("limit")) is not int or not 1 <= batch["limit"] <= 100)
        )
        or len(batch["items"]) > 200
        or (
            not batch["items"]
            and (not batch.get("cross_chunk") or any(batch["population"].values()))
        )
    ):
        raise ValueError("invalid audit sample")
    seen = set()
    for row in batch["items"]:
        if (
            not isinstance(row, dict)
            or row.get("kind") not in KINDS
            or not isinstance(row.get("id"), str)
            or not j.HEX.fullmatch(row["id"])
            or not isinstance(row.get("head"), str)
            or not j.SHA.fullmatch(row["head"])
            or row["id"] in seen
        ):
            raise ValueError("invalid sample identity")
        seen.add(row["id"])
    links = batch.get("matches", {})
    if not isinstance(links, dict):
        raise ValueError("invalid matches")
    for key, m in links.items():
        if (
            key not in seen
            or not isinstance(m, dict)
            or type(m.get("revision")) is not int
            or m["revision"] <= 0
            or not all(
                isinstance(m.get(k), str) and j.HEX.fullmatch(m[k])
                for k in ("report", "control")
            )
            or not isinstance(m.get("result"), str)
            or not re.fullmatch("absent|[1-9][0-9]{0,6}", m["result"])
        ):
            raise ValueError("invalid report match")
    return batch


def records(root):
    settings = root / "settings.json"
    registered = (
        json.loads(settings.read_text())["slugs"] if settings.exists() else None
    )
    for job in j.records(root):
        if registered is None or job.get("repo") in registered:
            yield job


def exposed(job, run):
    """Bind the original pass to the exact fragment that received a hint."""
    contexts = job.get("hint_contexts")
    context = run.get("context")
    return (
        type(job.get("chunks")) is int
        and job["chunks"] > 1
        and 1 <= run["chunk"] <= job["chunks"]
        and run.get("verified") is True
        and run.get("cached") is False
        and isinstance(context, str)
        and j.HEX.fullmatch(context)
        and isinstance(contexts, dict)
        and contexts.get(str(run["chunk"])) == context
    )


def eligible(jobs, cross_chunk=False):
    seen = set()
    for key, kind, job, run, row in j.identities(jobs):
        if (
            key in seen
            or not isinstance(job.get("head"), str)
            or not j.SHA.fullmatch(job["head"])
            or not isinstance(run.get("id"), str)
            or not j.HEX.fullmatch(run.get("id") or "")
            or run.get("role") not in ev.ROLES
            or type(run.get("chunk")) is not int
            or type(job.get("number")) is not int
            or not isinstance(run.get("provider"), str)
            or run["provider"].split(":")[0] not in ("agy", "claude", "codex")
            or not isinstance(run.get("observations"), list)
            or (cross_chunk and not exposed(job, run))
        ):
            continue
        seen.add(key)
        yield key, kind, job, run


def pools_for(root, fresh, cross_chunk=False):
    import review

    terminal = (
        job
        for job in records(root)
        if job.get("status") in (*ev.DELIVERED, "incomplete", "interrupted")
    )
    recent = list(islice(terminal, 100))
    if fresh:
        # A later push to a PR reviewed before the change is not held out.
        previous = {
            (job["repo"], job["number"])
            for job in chain(recent, terminal)
            if job.get("review_version") != review.REVIEW_VERSION
        }
        recent = [
            job
            for job in recent
            if (job["repo"], job["number"]) not in previous
            and job.get("review_version") == review.REVIEW_VERSION
        ]
    if cross_chunk:
        recent = [
            job for job in recent if job.get("review_version") == review.REVIEW_VERSION
        ]
    import families as independent

    held = independent.held(root)
    recent = [job for job in recent if independent.family(job) not in held]
    pools = {k: [] for k in KINDS}
    families = set()
    for key, kind, job, _ in eligible(recent, cross_chunk):
        pools[kind].append(dict(id=key, kind=kind, head=job["head"]))
        families.add((job["repo"], job["number"]))
    return pools, len(families)


def store(root, batch, name=ACTIVE):
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp) / name
        with stage.open("w") as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(batch, f)
            f.flush()
            os.fsync(f.fileno())
        stage.replace(root / name)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def report_id(job):
    claims = job.get("findings")
    if not isinstance(claims, list) or (
        not claims and job.get("review_result") != "clear" and job["status"] != "clear"
    ):
        return None
    return fingerprint([job["repo"], job["number"], job["head"], job["status"], claims])


def final_report(root, batch, key):
    if not batch or not j.HEX.fullmatch(key):
        raise ValueError("expected a sampled pass")
    entry = next(
        (x for x in batch["items"] if x["id"] == key and x["kind"] == "audit"), None
    )
    job = next(
        (
            job
            for k, kind, job, _ in eligible(records(root), batch.get("cross_chunk"))
            if k == key and kind == "audit"
        ),
        None,
    )
    grades = j.latest(j.history(root))
    if (
        not entry
        or not job
        or job["head"] != entry["head"]
        or not report_id(job)
        or j.outcome(grades, key, job["head"]) not in ("caught", "missed")
    ):
        raise ValueError(
            "expected an independently graded positive pass and a final report"
        )
    return dict(
        report=report_id(job),
        revision=grades[key]["revision"],
        status=job["status"],
        findings=job["findings"],
    )


def match_report(root, key, revision, report, target, result, confirmation):
    """Record a private adjudication. No inference from shared paths or alerts."""
    with (root / "audit-sample.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        batch = load(root)
        final = final_report(root, batch, key)
        if (
            confirmation != "confirm"
            or not ev.TOKEN.fullmatch(target)
            or revision != str(final["revision"])
            or report != final["report"]
        ):
            raise ValueError(
                "confirm the current final report, revision and control token"
            )
        if result not in ("unknown", "absent") and not (
            re.fullmatch("[1-9][0-9]{0,6}", result)
            and int(result) <= len(final["findings"])
        ):
            raise ValueError("expected a one-based finding number, absent or unknown")
        control = fingerprint([report, target])
        links = batch.setdefault("matches", {})
        if result == "unknown":
            links.pop(key, None)
        else:
            grades = j.latest(j.history(root))
            for other, m in links.items():
                if (
                    other == key
                    or report != m["report"]
                    or grades.get(other, {}).get("revision") != m["revision"]
                ):
                    continue
                if (control == m["control"] and result != m["result"]) or (
                    control != m["control"]
                    and result == m["result"]
                    and result != "absent"
                ):
                    raise ValueError("inconsistent control match in this report")
            links[key] = dict(
                revision=final["revision"],
                report=report,
                control=control,
                result=result,
            )
        store(root, batch)
        return dict(result=result)


def council(batch, items, missing):
    """One control per report and defect, even if several roles audited it."""
    targets = {}
    rescued = dropped = 0
    pending = missing.count("audit")
    for item in items:
        if item["kind"] != "audit" or item["label"] in ("clean", "false-alert"):
            continue
        if item.get("targets"):
            for index in item["targets"]:
                targets[item["report"], str(index)] = isinstance(index, int)
            retained = any(isinstance(i, int) for i in item["targets"])
            rescued += int(retained and item["label"] == "missed")
            dropped += int(not retained and item["label"] == "caught")
            continue
        m = batch.get("matches", {}).get(item["id"])
        if (
            not m
            or item["label"] == "unknown"
            or item["revision"] != m["revision"]
            or not item["report"]
            or item["report"] != m["report"]
        ):
            pending += 1
            continue
        found = m["result"] != "absent"
        if found and int(m["result"]) > item["claim_count"]:
            pending += 1
            continue
        targets[(m["report"], m["result"]) if found else m["control"]] = found
        rescued += int(found and item["label"] == "missed")
        dropped += int(not found and item["label"] == "caught")
    caught = sum(targets.values())
    return dict(
        caught=caught,
        missed=len(targets) - caught,
        pending=pending,
        rescued_passes=rescued,
        dropped_passes=dropped,
        coverage=None if pending else ev.ratio(caught, len(targets)),
    )


def change(root, action, arg):
    with (root / "audit-sample.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = load(root)
        if action == "close":
            if not current or current["batch"] != arg:
                raise ValueError("expected the current batch ID")
            (root / ACTIVE).rename(root / f"audit-sample-{arg}.json")
            return dict(closed=arg)
        if current:
            raise ValueError("sample active, close it explicitly before drawing again")
        if not re.fullmatch(r"[1-9][0-9]?|100", arg):
            raise ValueError("expected 1 to 100 per group")
        batch = draw(root, action, int(arg))
        store(root, batch)
        return batch


def draw(root, action, limit, *, rotating=False):
    cross_chunk = action == "cross-chunk"
    pools, _ = pools_for(root, action == "fresh", cross_chunk)
    if rotating:
        used = set()
        for path in root.glob("audit-sample-*.json"):
            if not path.is_symlink() and re.fullmatch(
                r"audit-sample-[0-9a-f]{32}\.json", path.name
            ):
                archive = json.loads(path.read_text())
                if archive.get("cross_chunk"):
                    used.update(row["id"] for row in archive["items"])
        pools = {
            k: [r for r in pool if r["id"] not in used] for k, pool in pools.items()
        }
    # Separate simple random samples. Include previously judged items and
    # both silent and alerting passes, giving each pass equal probability.
    rng = secrets.SystemRandom()
    selected = [rng.sample(pool, min(limit, len(pool))) for pool in pools.values()]
    items = [row for pair in zip_longest(*selected) for row in pair if row]
    if not items and not cross_chunk:
        raise ValueError("no attributable observations or passes")
    batch = dict(
        version=1,
        batch=secrets.token_hex(16),
        started=int(time.time()),
        items=items,
        population={k: len(v) for k, v in pools.items()},
        fresh=action == "fresh",
    )
    if cross_chunk:
        batch.update(cross_chunk=True, limit=limit)
    return batch


def collect(root):
    """Refresh observations and rotate closed cross-chunk batches under one lock."""
    import families

    try:
        families.collect(root)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        # A busy or unavailable family ledger cannot stall the specialist lane.
        pass
    if not (root / ACTIVE).exists() and not (root / "settings.json").exists():
        return
    with (root / "audit-sample.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        import autogrades

        prior = load(root)
        batch = autogrades.refresh(root, prior)
        if not batch or not batch["items"]:
            limit = (prior or {}).get("limit", 12)
            frozen = draw(root, "cross-chunk", limit, rotating=True)
            if not batch or frozen["items"]:
                store(root, frozen)


def metrics(items, costs, missing=()):
    counts = Counter(x["label"] for x in items)
    audits = [x for x in items if x["kind"] == "audit"]
    findings = len(items) - len(audits) + missing.count("finding")
    passes = len(audits) + missing.count("audit")
    positives = counts["caught"] + counts["missed"]
    negatives = counts["clean"] + counts["false-alert"]
    correct = counts["confirmed"] + counts["deferred"]
    graded = correct + counts["incorrect"]
    done = positives + negatives == passes
    prices = [costs.get(x["id"]) for x in audits]
    seconds = [x["seconds"] for x in audits]
    usd = (
        sum(prices)
        if passes
        and len(prices) == passes
        and all(type(p) in (int, float) and 0 <= p <= 1e9 for p in prices)
        else None
    )
    return dict(
        findings=findings,
        passes=passes,
        silent=sum(x["silent"] for x in audits),
        graded=graded,
        duplicates=counts["duplicate"],
        incorrect=counts["incorrect"],
        audited=positives + negatives,
        caught=counts["caught"],
        missed=counts["missed"],
        clean=counts["clean"],
        false_alerts=counts["false-alert"],
        precision=(
            ev.ratio(correct, graded)
            if graded + counts["duplicate"] == findings
            else None
        ),
        recall=ev.ratio(counts["caught"], positives) if done else None,
        false_alert_rate=ev.ratio(counts["false-alert"], negatives) if done else None,
        seconds=(
            sum(seconds)
            if passes and len(seconds) == passes and all(map(ev.duration, seconds))
            else None
        ),
        usd=usd,
        caught_per_usd=ev.ratio(counts["caught"], usd) if done else None,
    )


def resolve(batch, jobs, events, automatic=None):
    accepted = (automatic or {}) | j.latest(events)
    want = {x["id"] for x in batch["items"]}
    index = {
        key: (kind, job, run)
        for key, kind, job, run in eligible(jobs, batch.get("cross_chunk"))
        if key in want
    }
    missing, items = [], []
    for row in batch["items"]:
        key = row["id"]
        found = index.get(key)
        if not found or found[0] != row["kind"] or found[1]["head"] != row["head"]:
            missing.append(row["kind"])
            continue
        kind, job, run = found
        model = run.get("model")
        if not isinstance(model, str) or not ev.TOKEN.fullmatch(model):
            model = "unknown"
        items.append(
            dict(
                id=key,
                kind=kind,
                number=job["number"],
                head=job["head"][:8],
                role=run["role"],
                chunk=run["chunk"],
                followup=job.get("scope", {}).get("mode") == "incremental",
                revision=accepted.get(key, {}).get("revision", 0),
                label=j.outcome(accepted, key, job["head"]),
                provider=run["provider"].split(":")[0],
                model=model,
                silent=not run["observations"],
                seconds=run.get("seconds"),
                family=(job["repo"], job["number"]),
                report=report_id(job) if kind == "audit" else None,
                claim_count=len(job.get("findings") or []),
                targets=(
                    (automatic or {}).get(key, {}).get("targets", [])
                    if not accepted.get(key, {}).get("revision")
                    else []
                ),
            )
        )
    return items, missing


def queue(items, include_resolved=False):
    # Never disclose model, previous suggestions or whether a pass was silent.
    fields = (
        "id",
        "kind",
        "number",
        "head",
        "role",
        "chunk",
        "followup",
        "revision",
        "label",
    )
    pending = [x for x in items if include_resolved or x["label"] == "unknown"]
    return [
        {k: x[k] for k in fields}
        for x in sorted(pending, key=lambda x: bool(x["revision"]))
    ]


def command(root, args):
    if args in (["available"], ["available", "cross-chunk"]):
        pools, families = pools_for(root, len(args) == 1, len(args) == 2)
        return dict(families=families, population={k: len(v) for k, v in pools.items()})
    if len(args) == 2 and args[0] == "final":
        return final_report(root, load(root), args[1])
    if len(args) == 7 and args[0] == "match":
        return match_report(root, *args[1:])
    costs = {}
    path = root / "audit-costs.json"
    if (not args or args[0] in ("start", "fresh", "cross-chunk")) and path.is_file():
        costs = json.loads(path.read_text())
        if not isinstance(costs, dict):
            raise ValueError("expected an object of per-pass USD costs")
    if len(args) == 2 and args[0] in ("start", "fresh", "cross-chunk", "close"):
        batch = change(root, *args)
        if args[0] == "close":
            return batch
    elif args in ([], ["queue"], ["members"]):
        batch = load(root)
        if not batch:
            raise ValueError("start a sample first")
    else:
        raise ValueError(
            "evaluate sample [start COUNT | available [cross-chunk] | cross-chunk COUNT | fresh COUNT | queue | members | final ID | match ID REV REPORT TARGET INDEX confirm | close BATCH]"
        )
    import autogrades

    heads = {item["head"] for item in batch["items"]}
    jobs = [job for job in records(root) if job.get("head") in heads]
    events = j.history(root)
    items, missing = resolve(
        batch, jobs, events, autogrades.project(root, jobs, events)
    )
    if args in (["queue"], ["members"]):
        rows = queue(items, include_resolved=args == ["members"])
        if args == ["members"]:
            by_id = {x["id"]: x for x in items}
            for row in rows:
                if row["label"] in ("caught", "missed"):
                    row["needs_match"] = bool(
                        council(batch, [by_id[row["id"]]], [])["pending"]
                    )
        return rows
    groups = defaultdict(list)
    for x in items:
        groups[x["provider"], x["model"], x["role"]].append(x)
    return dict(
        batch=batch["batch"],
        population=batch["population"],
        missing=len(missing),
        pending=len(queue(items)),
        families=len({x["family"] for x in items}),
        overall=metrics(items, costs, missing),
        fresh=batch.get("fresh", False),
        cross_chunk=batch.get("cross_chunk", False),
        waiting=not batch["items"],
        council=council(batch, items, missing),
        # A vanished record can belong to any model. Do not silently drop
        # it from one model's denominator and make that model look complete.
        rows=(
            []
            if missing
            else [
                dict(
                    provider=p,
                    model=m,
                    role=r,
                    families=len({x["family"] for x in g}),
                    **metrics(g, costs),
                )
                for (p, m, r), g in sorted(groups.items())
            ]
        ),
    )
