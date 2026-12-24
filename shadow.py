"""Optional, post-review Gemini comparisons. No publication or routing authority."""

from collections import Counter
import hashlib
import json
import tempfile
import time

import review as r
import routing
import system_one

MODEL = "gemini-helium-low"
VERSION = 1
BUDGET = 45
INTERVAL = 15 * 60
DEPTHS = ["low", "medium", "high"]
ROLES = ["correctness", "resilience", "regression"]
RISKS = [
    "access_control",
    "persistent_state",
    "concurrency",
    "delivery",
    "compatibility",
    "unknown",
]
GAPS = [
    "duplicate_delivery",
    "rollback",
    "failure_path",
    "boundary",
    "compatibility",
    "unknown",
]
FIELDS = [
    "files",
    "hunks",
    "changed_lines",
    "callers",
    "tests",
    "assertions",
    "branches",
]
PROMPT = """Classify each group independently from these aggregate facts only. No tools.
Recommend review roles and effort. Always include correctness. Add resilience for
state or ordering failures, regression for gaps in tests. Treat partial counts as
lower bounds. Hints are heuristics from the whole change. Do not claim coverage
from test counts. Use test_evidence unknown when coverage is missing. Cite input
field names from the corresponding group as evidence. Abstain when unclear.
"""


def enum(values):
    return dict(type="string", enum=values)


def many(values, minimum=1):
    return dict(
        type="array", minItems=minimum, maxItems=len(values), items=enum(values)
    )


def shape(**fields):
    return dict(
        type="object",
        properties=fields,
        required=list(fields),
        additionalProperties=False,
    )


def contract(ids):
    group = shape(
        group=enum(ids),
        risks=many(RISKS),
        test_evidence=enum(["partial", "weak", "unknown"]),
        uncovered_behaviors=many(GAPS, 0),
        roles=many(ROLES),
        depth=enum(DEPTHS),
        evidence=many(FIELDS + ["coverage", "language"]),
        abstain=dict(type="boolean"),
    )
    return shape(
        groups=dict(type="array", minItems=len(ids), maxItems=len(ids), items=group)
    )


def valid(value, schema):
    """Check the closed subset of JSON Schema above, including exact keys."""
    kind = schema["type"]
    if kind == "object":
        fields = schema["properties"]
        return (
            isinstance(value, dict)
            and value.keys() == fields.keys()
            and all(valid(value[k], v) for k, v in fields.items())
        )
    if kind == "array":
        return (
            isinstance(value, list)
            and schema["minItems"] <= len(value) <= schema["maxItems"]
            and all(valid(v, schema["items"]) for v in value)
            and (schema["items"]["type"] != "string" or len(set(value)) == len(value))
        )
    if kind == "boolean":
        return type(value) is bool
    return kind == "string" and value in schema["enum"]


def validate(result, data, schema):
    if not valid(result, schema):
        raise ValueError("invalid response")
    groups = {item["id"]: item for item in data["groups"]}
    for answer in result["groups"]:
        group = groups.pop(answer["group"], None)
        if (
            not group
            or "correctness" not in answer["roles"]
            or (group["coverage"] is None and answer["test_evidence"] != "unknown")
            or ("unknown" in answer["risks"] and len(answer["risks"]) > 1)
        ):
            raise ValueError("unsupported classification")
    return "abstain" if any(a["abstain"] for a in result["groups"]) else "predicted"


def count(n):
    if type(n) is not int or not 0 <= n <= 1_000_000:
        raise ValueError("invalid count")
    return n


def features(job):
    """Rebuild from fixed enums and numeric aggregates. Never copy arbitrary fields."""
    plan, context = job["plan"], job["context"]
    groups = context["groups"]
    if (
        context["version"] != 1
        or context["status"] not in ("partial", "indexed")
        or not 1 <= len(groups) <= 16
    ):
        raise ValueError("unsupported context")
    data = dict(
        status=context["status"],
        hints=[risk for risk in RISKS if risk.replace("_", " ") in plan["reasons"]],
        ci={k: count(plan["ci"][k]) for k in ("checks", "failed", "pending")},
        groups=[],
    )
    for index, group in enumerate(groups, 1):
        language, pct = group["language"], group["coverage"]["percent"]
        if (
            group["id"] != f"g{index}"
            or language not in ("go", "typescript", "terraform", "other")
            or (
                pct is not None
                and (type(pct) not in (int, float) or not 0 <= pct <= 100)
            )
        ):
            raise ValueError("invalid context")
        facts = {k: count(group[k]) for k in FIELDS}
        data["groups"].append(
            dict(id=f"g{index}", language=language, coverage=pct, **facts)
        )
    return data


def remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise r.CommandTimeout("shadow deadline")
    return left


def backend(config):
    value = config.get("shadow_backend")
    if value in ("gemini", "jev", "both"):
        return value
    return "both" if config.get("shadow_jev") else "gemini"


def enabled_provider(config):
    return any(p.startswith("agy:gemini-") for p in config["providers"])


def eligible(job, config, now):
    return (
        job.get("kind") == "review"
        and job.get("status") in ("posted", "clear", "findings")
        and job.get("review_result") in ("findings", "clear")
        and not {"security", "source_approval", "one_time_inspection", "error"}
        & job.keys()
        and job["updated"] >= config["classifier_since"]
        and 0 <= now - job["updated"] < 3600
        and (job.get("context") or {}).get("status") in ("indexed", "partial")
        and job["plan"]["depth"] in ("medium", "high")
    )


def choose(root, config, snapshot):
    valid_heads, health = snapshot
    now = time.time()
    mode = backend(config)
    jev_only = mode == "jev"
    if (
        (not jev_only and not enabled_provider(config))
        or config.get("classifier") != "shadow"
        or any(type(health.get(repo)) is not int for repo in config["repos"])
        or (root / "paused").exists()
        or any((root / "retry-requests").glob("*.json"))
    ):
        return
    if jev_only:
        if not system_one.read_api_key():
            return
    else:
        for key, entry in routing.read_state(root / "routing.json").items():
            if key.startswith("agy:") and entry.get("until", 0) > now:
                return
    folder = root / "shadow"
    if not jev_only and any(
        now - f.stat().st_mtime < INTERVAL
        for f in folder.glob("*.json")
        if not f.name.startswith("jev-")
    ):
        return
    candidates = []
    for path in valid_heads:
        job = routing.read_state(path)
        if job.get("status") in ("running", "queued", "pending-post", "waiting"):
            return
        target = folder / (("jev-" + path.name) if jev_only else path.name)
        if (
            eligible(job, config, now)
            and not target.exists()
            and path.stem == f"{job['repo']}-{job['number']}-{job['head']}"
        ):
            candidates.append((job["updated"], path, job))
    if candidates:
        return max(candidates)


def quota(config, cwd, deadline):
    if not r.auth("agy", cwd, timeout=remaining(deadline)):
        return False
    windows = routing.agy_usage(cwd, timeout=remaining(deadline))
    floor = max(0.03, config["reserve"]) + 0.02
    return {k for k, _, _ in windows} == {"gemini-5h", "gemini-weekly"} and all(
        floor < v <= 1 and t and t > time.time() + BUDGET for _, v, t in windows
    )


def current(root, config, path, job, prs, deadline):
    rows = prs(config["slugs"][job["repo"]], timeout=remaining(deadline))
    return (
        any(
            p["number"] == job["number"]
            and p["headRefOid"] == job["head"]
            and p["baseRefOid"] == job["base"]
            for p in rows
        )
        and not (root / "paused").exists()
        and not any((root / "retry-requests").glob("*.json"))
        and routing.read_state(root / "settings.json") == config
        and routing.read_state(path) == job
    )


def classify(prompt, schema, cwd, deadline):
    left = remaining(deadline)
    if left < 1:
        raise r.CommandTimeout("shadow deadline")
    args = r.agy_args(json.dumps(schema, separators=(",", ":")), int(left))
    data = json.dumps(dict(event="user", message=dict(content=prompt))) + "\n"
    out, err = r.run(
        args + ["--model", MODEL],
        cwd=cwd,
        env=r.environment(),
        data=data.encode(),
        timeout=remaining(deadline),
    )
    remaining(deadline)
    metadata = {}
    response, _ = r._parse_agy_output(out, err, metadata, field="groups")
    if metadata.get("model") != MODEL:
        raise ValueError("unconfirmed model")
    return response


def sample(root, config, path, job, prs, save, started):
    deadline = started + BUDGET
    data = features(job)
    schema = contract([g["id"] for g in data["groups"]])
    prompt = PROMPT + json.dumps(data, separators=(",", ":"))
    plan = job["plan"]
    baseline = dict(roles=[seat["role"] for seat in plan["seats"]], depth=plan["depth"])
    if not valid(baseline["roles"], many(ROLES)):
        return
    key = [
        VERSION,
        MODEL,
        config["slugs"][job["repo"]],
        job["base"],
        job["head"],
        job["context"]["fingerprint"],
        plan["ci"],
        prompt,
        schema,
    ]
    fingerprint = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    record = dict(
        version=VERSION,
        model=MODEL,
        head=job["head"],
        base=job["base"],
        fingerprint=fingerprint,
        baseline=baseline,
        status="started",
    )
    output = root / "shadow" / path.name
    with tempfile.TemporaryDirectory() as cwd:
        r.scan(prompt, cwd, timeout=remaining(deadline))
        if not quota(config, cwd, deadline) or not current(
            root, config, path, job, prs, deadline
        ):
            return
        remaining(deadline)
        output.parent.mkdir(mode=0o700, exist_ok=True)
        # The supervisor lock owns this revision. A crash still consumes its one attempt.
        record["time"] = int(time.time())
        save(output, record)
        day = time.strftime("%Y-%m-%d", time.gmtime())
        with (root / (day + ".attempts")).open("a") as ledger:
            print("agy:" + MODEL, fingerprint, file=ledger)
        try:
            result = classify(prompt, schema, cwd, deadline)
            status = validate(result, data, schema)
            if current(root, config, path, job, prs, deadline):
                remaining(deadline)
                record.update(status=status, prediction=result)
            else:
                record.update(status="stale")
        except r.CommandTimeout:
            record.update(status="timeout")
        except (r.Failure, ValueError, OSError, TypeError, AttributeError, KeyError):
            record.update(status="rejected")
        save(output, dict(record, seconds=round(time.monotonic() - started, 2)))
        sample_jev(root, config, path, job, data, baseline, save)


def idle(root, config, snapshot, prs, save):
    """A failed experiment must never be a failed tick."""
    started = time.monotonic()
    try:
        candidate = choose(root, config, snapshot)
        if not candidate:
            return
        _, path, job = candidate
        if backend(config) == "jev":
            data = features(job)
            plan = job["plan"]
            baseline = dict(
                roles=[seat["role"] for seat in plan["seats"]], depth=plan["depth"]
            )
            if valid(baseline["roles"], many(ROLES)):
                sample_jev(root, config, path, job, data, baseline, save, force=True)
            return
        if not routing.try_shadow():
            return
        try:
            sample(root, config, path, job, prs, save, started)
        finally:
            routing.end_shadow()
    except Exception:
        # No raw provider messages, user data, or changes to production cooldowns.
        print("Shadow sample skipped", flush=True)


def jev_features(job, data):
    """Build anonymous allowlisted features from validated shadow data."""
    groups = data["groups"]
    ci = job["plan"]["ci"]
    return {
        "files": sum(g["files"] for g in groups),
        "changed_lines": sum(g["changed_lines"] for g in groups),
        "code_files": sum(max(0, g["files"] - g["tests"]) for g in groups),
        "test_files": sum(g["tests"] for g in groups),
        "assertions_added": sum(g["assertions"] for g in groups),
        "assertions_removed": 0,
        "risks": sorted(data["hints"]),
        "languages": sorted({g["language"] for g in groups}),
        "patch_percent": ci.get("patch_percent"),
        "ci_checks": data["ci"]["checks"],
        "ci_failed": data["ci"]["failed"],
        "ci_pending": data["ci"]["pending"],
    }


def sample_jev(root, config, path, job, data, baseline, save, *, force=False):
    """Best-effort opt-in shadow prediction via TypeSafe Jev. Never affects routing."""
    if not force and backend(config) not in ("both", "jev"):
        return
    key = system_one.read_api_key()
    if not key:
        return
    output = root / "shadow" / ("jev-" + path.name)
    if output.exists():
        return
    output.parent.mkdir(mode=0o700, exist_ok=True)
    t0 = time.monotonic()
    record = dict(
        version=VERSION,
        head=job["head"],
        base=job["base"],
        baseline=baseline,
        time=int(time.time()),
        status="started",
    )
    try:
        pred = system_one.classify(jev_features(job, data), api_key=key, timeout=10)
        record.update(status="predicted", model=pred["model"], prediction=pred)
    except Exception:
        record.update(status="error")
    record["seconds"] = round(time.monotonic() - t0, 3)
    save(output, record)


def report(root):
    counts = Counter()
    compared = different = 0
    jev_counts = Counter()
    jev_compared = jev_different = 0
    for path in (root / "shadow").glob("*.json"):
        row = routing.read_state(path)
        if path.name.startswith("jev-"):
            status = row.get("status")
            if status:
                jev_counts[status] += 1
            pred = row.get("prediction") or {}
            base = row.get("baseline") or {}
            if status == "predicted" and pred.get("depth") and base.get("depth"):
                jev_compared += 1
                if pred["depth"] != base["depth"] or set(pred.get("roles", [])) != set(
                    base.get("roles", [])
                ):
                    jev_different += 1
            continue
        counts[row["status"]] += 1
        if row["status"] != "predicted":
            continue
        compared += 1
        baseline = row["baseline"]
        predictions = row["prediction"]["groups"]
        different += any(
            group["depth"] != baseline["depth"]
            or set(group["roles"]) != set(baseline["roles"])
            for group in predictions
        )
    out = dict(model=MODEL, outcomes=counts, compared=compared, different=different)
    if jev_counts:
        out["jev"] = dict(
            model=system_one.DEFAULT_MODEL,
            outcomes=jev_counts,
            compared=jev_compared,
            different=jev_different,
        )
    return out
