"""Bounded, local post-review coverage. Never mutate the review or its inputs."""

import hashlib
import json
import time

import audits
import context_index as ctx
import evaluation
import families
import judgments
import review

FILE = "late-coverage.json"
DAY = 86400
# Retry transient failures and unfinished runs. Stop after the final attempt.
DELAYS = (90, 300, 900, 3600)
ERRORS = (
    OSError,
    ValueError,
    TypeError,
    AttributeError,
    KeyError,
    IndexError,
    review.Failure,
)


def load(root):
    path = root / FILE
    if path.is_file() and not path.is_symlink():
        try:
            data = json.loads(path.read_text())
            if isinstance(data, dict):
                return data
        except ERRORS:
            pass
    return {}


def key(job, config):
    repo = job["repo"]
    slug = config["slugs"][repo]
    trust = config["coverage"][slug]
    return audits.fingerprint(
        [
            slug,
            trust,
            repo,
            job["number"],
            job["merge_base"],
            job["base"],
            job["head"],
            job["updated"],
            job["context"]["fingerprint"],
        ]
    )


def recovered(job, config, cache):
    try:
        c = cache[key(job, config)]["coverage"]
        if (
            (
                c["percent"] is None
                or (type(c["percent"]) in (float, int) and 0 <= c["percent"] <= 100)
            )
            and type(c["total"]) is int
            and type(c["covered"]) is int
            and 0 <= c["covered"] <= c["total"] <= review.MAX_PATCH_BYTES
            and c["total"] > 0
        ):
            return c
    except ERRORS:
        pass
    return None


def candidate(job, config):
    # Only completed, originally indexed reviews of a registered exact head.
    context = job.get("context") or {}
    if (
        job.get("kind") != "review"
        or job.get("status") not in evaluation.DELIVERED
        or job.get("complete") is not True
        or job.get("skipped")
        or not job["plan"]["code_files"]
        or context.get("provenance")
        or context["coverage"]["total"] != 0
        or not all(
            judgments.SHA.fullmatch(job[k]) for k in ("base", "head", "merge_base")
        )
    ):
        return False
    slug = config["slugs"][job["repo"]]
    inputs = dict(context)
    digest = inputs.pop("fingerprint")
    return (
        digest
        == hashlib.sha256(
            json.dumps([slug, job["head"], inputs], sort_keys=True).encode()
        ).hexdigest()
    )


def measure(job, config):
    directory = config["repos"][job["repo"]]
    slug = config["slugs"][job["repo"]]
    trust = config["coverage"][slug]
    head, base = job["head"], job["merge_base"]
    ctx.require(review.github_origin(directory)[0] == slug)
    ctx.require(
        ctx.git(directory, "merge-base", job["base"], head).decode().strip() == base
    )
    # Read only committed objects. No checkout, test execution or worktree files.
    opts = ("diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color")
    names = ctx.git(directory, *opts, "--name-only", "-z", base, head)
    paths = names.decode().rstrip("\0").split("\0")
    patch = ctx.git(
        directory,
        *opts,
        "--submodule=short",
        "--no-indent-heuristic",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "--unified=5",
        base,
        head
    )
    files = ctx.changes(paths, patch)
    reports, source = ctx.artifact(directory, slug, head, trust)
    return dict(coverage=ctx.coverage(files, reports), provenance=source)


def refresh(root, config):
    """One timer owner, at most two heads per tick. Prefer fresh, due work."""
    now = int(time.time())
    old = load(root)
    entries = {
        k: v
        for k, v in old.items()
        if isinstance(v, dict) and type(v.get("expires")) is int and v["expires"] > now
    }
    held = families.held(root)
    pending = []
    for job in audits.records(root):
        try:
            age = now - job["updated"]
            if not 0 <= age < 3 * DAY or families.family(job) in held:
                continue
            if not candidate(job, config):
                continue
            token = key(job, config)
            record = entries.get(token)
            if record is not None and record.get("next", now + 1) > now:
                continue
            pending.append((job["updated"], token, job))
        except ERRORS:
            continue
    deadline = time.monotonic() + 8
    for updated, token, job in sorted(pending, key=lambda item: -item[0])[:2]:
        if time.monotonic() > deadline:
            break
        attempt = entries.get(token, {}).get("attempt", 0)
        record = dict(expires=updated + 14 * DAY, attempt=attempt + 1)
        try:
            record.update(measure(job, config))
            record["observed"] = int(time.time())
        except ctx.NoReport:
            record["absent"] = True
        except ERRORS:
            if attempt < len(DELAYS):
                record["next"] = now + DELAYS[attempt]
        entries[token] = record
    if entries != old:
        audits.store(root, entries, FILE)


def background(root, config):
    try:
        refresh(root, config)
    except Exception:
        # Optional evidence cannot interrupt live delivery or log private input.
        return
