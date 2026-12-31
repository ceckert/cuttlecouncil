"""Bounded, local planning evidence. No source, paths or names in the result."""

import collections
import hashlib
import io
import json
from pathlib import PurePosixPath
import re
import stat
import zipfile

import planner
import review as r

MAX_FILES = 48
MAX_GROUPS = 16
MAX_REPORT = 2_000_000
MAX_ARCHIVE = 512_000
DEFINITION = {
    "go": re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?(\w+)\b"),
    "typescript": re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
        r"(?:function|class|const|let|interface)\s+([\w$]+)"
    ),
    "terraform": re.compile(
        r'^\s*(?:resource|data|variable|module|output)\s+(?:"[^"]+"\s+)?"([\w-]+)"'
    ),
}
BRANCH = re.compile(r"\b(?:if|else|case|catch|switch|for_each|count)\b|\?")
ASSERT = re.compile(
    r"\b(?:assert\w*|expect|require|should|\w\.Fatalf?|\w\.Errorf?)\b", re.I
)


def language(path):
    if path.endswith(".go"):
        return "go"
    if path.endswith((".ts", ".tsx", ".mts", ".cts")):
        return "typescript"
    if path.endswith((".tf", ".tftest.hcl")):
        return "terraform"
    return "other"


def is_test(path):
    return bool(planner.TEST.search(path) or path.endswith(".tftest.hcl"))


def require(value):
    if not value:
        raise ValueError("unavailable context")


def changes(paths, raw):
    # Parse the exact prepared Git patch. A deletion still has a hunk and churn,
    # but no new executable line to compare against a head coverage report.
    require(0 < len(paths) <= 256 and len(raw) <= r.MAX_PATCH_BYTES)
    files = {}
    sections = re.split(r"(?m)^diff --git ", raw.decode())[1:]
    for path, section in zip(paths, sections, strict=True):
        header, _, body = section.partition("\n")
        require(header == f"a/{path} b/{path}" and path not in files)
        line = None
        data = files[path] = dict(hunks=0, changed_lines=0, added=set(), branches=0)
        for row in body.split("\n"):
            if match := r.HUNK.match(row):
                data["hunks"] += 1
                line = int(match[3])
            elif line is not None:
                if row.startswith(("-", "+")):
                    data["changed_lines"] += 1
                    if BRANCH.search(row[1:]):
                        data["branches"] += 1
                if row.startswith("+"):
                    data["added"].add(line)
                if row.startswith(("+", " ")):
                    line += 1
    return files


def git(directory, *args, data=None):
    out, _ = r.run(
        ["git", "--no-replace-objects", *args],
        cwd=directory,
        timeout=3,
        env=dict(r.environment(), GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0"),
        data=data,
    )
    return out


def neighbors(directory, head, files, cwd):
    """Read only bounded regular blobs at HEAD. Never import or evaluate them."""
    require(re.fullmatch("[0-9a-f]{40}", head))
    dirs = sorted(
        {str(PurePosixPath(p).parent) for p in files if language(p) != "other"}
    )
    partial = len(dirs) > 8
    candidates = {}
    for parent in dirs[:8]:
        tree = head + ":" + ("" if parent == "." else parent)
        # Directories removed on this head and oversized trees stay unknown.
        if int(git(directory, "cat-file", "-s", tree)) > r.LIMIT:
            partial = True
            continue
        for row in git(directory, "ls-tree", "-lz", tree).split(b"\0"):
            if not row:
                continue
            fields, name = row.split(b"\t", 1)
            mode, kind, oid, size = fields.split()
            path = str(PurePosixPath(parent) / name.decode())
            if language(path) == "other":
                continue
            if (
                mode not in (b"100644", b"100755")
                or kind != b"blob"
                or int(size) > r.LIMIT
            ):
                partial = True
                continue
            try:
                if r.source_paths([path]):
                    partial = True
                    continue
            except r.SecurityHold:
                partial = True
                continue
            candidates[path] = (oid, int(size))
    selected = {}
    budget = 4 * r.LIMIT
    for path in sorted(candidates, key=lambda p: (p not in files, not is_test(p), p)):
        oid, size = candidates[path]
        if len(selected) >= MAX_FILES or size > budget:
            partial = True
            continue
        selected[path] = (oid, size)
        budget -= size
    if not selected:
        return {}, True
    batch = b"".join(oid + b"\n" for oid, _ in selected.values())
    stream = io.BytesIO(git(directory, "cat-file", "--batch", data=batch))
    sources = {}
    for path, (oid, size) in selected.items():
        require(stream.readline().split() == [oid, b"blob", str(size).encode()])
        blob = stream.read(size)
        require(stream.read(1) == b"\n" and b"\0" not in blob)
        sources[path] = blob.decode()
    # One scan over complete blobs. A hit withholds the whole optional index.
    r.scan("\n\n".join(sources.values()), cwd)
    return sources, partial


def lcov(data):
    """Accept repo-relative LCOV lines. Never open any path named in a report."""
    require(0 < len(data) <= MAX_REPORT and b"\0" not in data)
    reports = {}
    path = None
    for row in data.decode().splitlines():
        require(len(row) <= 4096)
        if row.startswith("SF:"):
            require(path is None)
            path = row[3:].removeprefix("./")
            require(path and path not in reports and not path.startswith("/"))
            require(str(PurePosixPath(path)) == path and ".." not in path.split("/"))
            reports[path] = {}
        elif row == "end_of_record":
            require(path is not None)
            path = None
        elif row.startswith("DA:"):
            m = re.fullmatch(
                r"DA:([1-9][0-9]{0,8}),([0-9]{1,18})(?:,[A-Za-z0-9+/=]+)?", row
            )
            require(path is not None and m and int(m[1]) not in reports[path])
            reports[path][int(m[1])] = int(m[2]) > 0
        elif row and not re.match(
            r"^(TN|FN|FNDA|FNF|FNH|LF|LH|BRDA|BRF|BRH|VER):", row
        ):
            raise ValueError("unsupported report")
    require(path is None and reports)
    return reports


def github(path, *, cache=False):
    args = ["gh", "api", "--hostname", "github.com"]
    if cache:
        args.extend(["--cache", "24h"])
    out, _ = r.run([*args, "repos/" + path], env=r.environment(), timeout=5)
    require(len(out) <= MAX_ARCHIVE)
    return out


def collector_tree(pin):
    # Only query immutable full commits of the reviewed composite action.
    entries = json.loads(
        github(f"ceckert/cuttlecouncil/contents/actions?ref={pin}", cache=True)
    )
    (entry,) = [item for item in entries if item["path"] == "actions/coverage"]
    require(entry["type"] == "dir" and re.fullmatch("[0-9a-f]{40}", entry["sha"]))
    return entry["sha"]


# Only the literal versions in the audited producer's step layout may vary.
# Split into byte ranges so a placeholder in the workflow cannot match a pin.
NODE = re.compile(
    rb"(?m)(^      - uses: actions/setup-node@[0-9a-f]{40}\n"
    rb"        with:\n          node-version: ')[0-9]{1,3}(?:\.[0-9]{1,3}){2}('$)"
)
COLLECTOR = re.compile(
    rb"(?m)^      - uses: ceckert/cuttlecouncil/actions/coverage@([0-9a-f]{40})$"
)


def workflow_parts(directory, blob):
    require(int(git(directory, "cat-file", "-s", blob)) <= 16_384)
    raw = git(directory, "cat-file", "blob", blob)
    prefix, pin, suffix = COLLECTOR.split(raw)
    parts = NODE.split(prefix)
    require(len(parts) in (1, 4))
    return (parts, suffix), pin.decode()


def workflow_blob(directory, commit, workflow):
    entry = git(directory, "ls-tree", "-z", commit, "--", workflow)
    meta, path = entry.split(b"\t")
    mode, kind, blob = meta.decode().split()
    require(
        mode in ("100644", "100755")
        and kind == "blob"
        and path == workflow.encode() + b"\0"
    )
    require(re.fullmatch("[0-9a-f]{40}", blob))
    return blob


def ensure_tip(directory, slug, tip):
    """Fetch only GitHub's exact main object. Never move shared refs."""
    require(re.fullmatch("[0-9a-f]{40}", tip))
    try:
        kind = git(directory, "cat-file", "-t", tip)
    except r.Failure:
        origin, url = r.github_origin(directory)
        if origin != slug:
            raise r.Failure("unexpected origin")
        r.fetch_objects(directory, url, tip, timeout=10)
        kind = git(directory, "cat-file", "-t", tip)
    require(kind.strip() == b"commit")


def verify_workflow(directory, slug, head, trust):
    workflow = trust["workflow"]
    actual = workflow_blob(directory, head, workflow)
    if actual == trust["blob"]:
        return actual
    require(trust.get("follow_main") is True)
    approved, old = workflow_parts(directory, trust["blob"])
    candidate, new = workflow_parts(directory, actual)
    require(candidate == approved)

    # Use GitHub's tip, never the PR's base or a possibly stale tracking ref.
    ref = json.loads(github(f"{slug}/git/ref/heads/main"))
    require(ref["ref"] == "refs/heads/main" and ref["object"]["type"] == "commit")
    tip = ref["object"]["sha"]
    ensure_tip(directory, slug, tip)
    revisions = (
        git(
            directory,
            "log",
            "--no-show-signature",
            "--first-parent",
            "-4",
            "--format=%H",
            tip,
            "--",
            workflow,
        )
        .decode()
        .splitlines()
    )
    require(any(workflow_blob(directory, rev, workflow) == actual for rev in revisions))
    require(old == new or collector_tree(old) == collector_tree(new))
    return actual


class NoReport(ValueError):
    """Successful collector with no line report for this patch."""


def artifact(directory, slug, head, trust):
    """Require an approved workflow and a successful first-attempt same-repo push."""
    workflow = trust["workflow"]
    suite = trust["suite"]
    require(
        re.fullmatch(r"[\w.-]+/[\w.-]+", slug) and re.fullmatch("[0-9a-f]{40}", head)
    )
    require(re.fullmatch(r"\.github/workflows/[\w.-]+\.ya?ml", workflow))
    require(re.fullmatch(r"[\w-]{1,60}", suite))
    require(re.fullmatch("[0-9a-f]{40}", trust["blob"]))
    actual = verify_workflow(directory, slug, head, trust)

    def get(path):
        return github(f"{slug}/actions/{path}")

    name = workflow.split("/")[-1]
    runs = json.loads(
        get(f"workflows/{name}/runs?head_sha={head}&event=push&per_page=1")
    )
    run = runs["workflow_runs"][0]
    rid = run["id"]
    require(type(rid) is int and rid > 0 and run["run_attempt"] == 1)
    require(run["path"] == workflow and run["event"] == "push")
    require(run["head_sha"] == head and run["repository"]["full_name"] == slug)
    require(run["head_repository"]["full_name"] == slug)
    require(run["status"] == "completed" and run["conclusion"] == "success")
    report = json.loads(get(f"runs/{rid}/artifacts?name={suite}&per_page=2"))
    if report["total_count"] == 0 and report["artifacts"] == []:
        raise NoReport("no line artifact")
    require(report["total_count"] == 1)
    (item,) = report["artifacts"]
    require(item["name"] == suite and item["expired"] is False)
    require(type(item["id"]) is int and item["id"] > 0)
    require(0 < item["size_in_bytes"] <= MAX_ARCHIVE)
    source = item["workflow_run"]
    require(source["id"] == rid and source["head_sha"] == head)
    require(
        source["repository_id"]
        == source["head_repository_id"]
        == run["repository"]["id"]
    )
    raw = get(f'artifacts/{item["id"]}/zip')
    require(len(raw) == item["size_in_bytes"])
    require("sha256:" + hashlib.sha256(raw).hexdigest() == item["digest"])
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        (info,) = archive.infolist()
        require(info.filename == "lcov.info" and info.file_size <= MAX_REPORT)
        require(stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG))
        require(info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
        lines = lcov(archive.read(info))
    return lines, dict(run=rid, workflow_blob=actual, artifact=item["id"], suite=suite)


def coverage(files, reports):
    code = [
        p
        for p, f in files.items()
        if f["added"] and not is_test(p) and not planner.DOC.search(p)
    ]
    hits = [
        reports[p][line]
        for p in code
        for line in files[p]["added"]
        if line in reports.get(p, {})
    ]
    complete = all(reports.get(p) for p in code)
    return dict(
        covered=sum(hits),
        total=len(hits),
        percent=round(100 * sum(hits) / len(hits), 2) if hits and complete else None,
    )


def groups(files, sources, reports):
    # Static neighborhood of a changed unit. Link test/caller files by references
    # to declarations whose bodies overlap additions. No claims about dispatch.
    units = collections.defaultdict(dict)
    for path, change in files.items():
        units[(language(path), PurePosixPath(path).parent)][path] = change
    if len(units) > MAX_GROUPS:
        # Preserve hunk/churn totals without claiming a coherent graph.
        return [
            dict(
                id="g1",
                language="other",
                files=len(files),
                callers=0,
                tests=0,
                assertions=0,
                coverage=coverage(files, reports),
                **{
                    k: sum(v[k] for v in files.values())
                    for k in ("hunks", "branches", "changed_lines")
                },
            )
        ]
    result = []
    for (lang, parent), changed in units.items():
        symbols = set()
        for path in changed:
            if is_test(path) or path not in sources:
                continue
            symbol = None
            for n, row in enumerate(sources[path].split("\n"), 1):
                if match := DEFINITION[lang].match(row):
                    symbol = match[1]
                if symbol and n in changed[path]["added"]:
                    symbols.add(symbol)
        callers = tests = assertions = 0
        for path, source in sources.items():
            if language(path) != lang or PurePosixPath(path).parent != parent:
                continue
            if path not in changed or is_test(path):
                tokens = re.findall(
                    r"[\w-]+" if lang == "terraform" else r"[\w$]+", source
                )
                if path not in changed and symbols.isdisjoint(tokens):
                    continue
                if is_test(path):
                    tests += 1
                    assertions += len(ASSERT.findall(source))
                else:
                    callers += 1
        result.append(
            dict(
                id=f"g{len(result) + 1}",
                language=lang,
                files=len(changed),
                hunks=sum(v["hunks"] for v in changed.values()),
                changed_lines=sum(v["changed_lines"] for v in changed.values()),
                branches=sum(v["branches"] for v in changed.values()),
                callers=callers,
                tests=tests,
                assertions=assertions,
                coverage=coverage(changed, reports),
            )
        )
    return result


SCENARIOS = {
    "retry": (
        re.compile(r"retry|retries|backoff|timeout|requeue|attempt", re.I),
        "fail then retry and assert one durable effect",
    ),
    "concurrency": (
        re.compile(
            r"mutex|lock\(|atomic|async|await|goroutine|go\s+func|Promise\.all", re.I
        ),
        "reverse completion order and check for a stale write",
    ),
    "state": (
        re.compile(
            r"state|status|transition|persist|restore|cancel|resume|restart", re.I
        ),
        "restore prior state and verify the next transition",
    ),
    "branch": (BRANCH, "exercise both outcomes and assert the observable effect"),
}


def target_tests(lines, hits, plan, delta):
    """Rank exact added anchors, preferring trusted zero-hit lines. No source output."""
    if not isinstance(lines, dict) or not lines:
        return "", {}
    scores = plan.get("classifier") or {}
    repeat = scores.get("backend") == "jev" and bool(delta)
    preferred = (
        "concurrency"
        if repeat
        and (
            (scores.get("concurrency_failure_risk") or 0)
            > (scores.get("test_gap_risk") or 0)
        )
        else "retry"
    )
    candidates = {}
    positions = {}
    for (path, n), text in lines.items():
        position = positions.setdefault(path, len(positions) + 1)
        if is_test(path) or planner.DOC.search(path) or not text.strip():
            continue
        hit = hits.get((path, n))
        if hit is True or text.lstrip().startswith(("//", "#", "/*", "*")):
            continue
        for tag, (pattern, _) in SCENARIOS.items():
            if tag == "branch" and hit is not False:
                continue
            if pattern.search(text):
                rank = (
                    hit is not False,
                    (path, n) not in delta,
                    tag != preferred,
                    position,
                    n,
                )
                if tag not in candidates or rank < candidates[tag]:
                    candidates[tag] = rank
    selected = sorted(candidates, key=candidates.get)[:2]
    if not selected:
        return "", {}
    details = []
    for tag in selected:
        unknown, stable, _, position, n = candidates[tag]
        label = "coverage unknown" if unknown else "zero recorded hits"
        if repeat and not stable:
            label += ", changed since prior head"
        details.append(
            f"file with additions #{position}, +{n} ({label}): {SCENARIOS[tag][1]}"
        )
    return (
        "Test probes if applicable: "
        + " / ".join(details)
        + ". Require a demonstrated failure or concrete test gap. Coverage alone is no defect.\n",
        dict(
            scenarios=selected,
            measured=sum(not candidates[t][0] for t in selected),
            repeat=repeat and any(not candidates[t][1] for t in selected),
        ),
    )


def build(directory, slug, head, prepared, cwd, trust=None, *, hits=None):
    """Keep failures independent of production scope, provider calls and posting."""
    result = dict(version=1, status="unknown", groups=[], coverage=coverage({}, {}))
    try:
        paths, raw = prepared
        files = changes(paths, raw)
        reports = {}
        if trust:
            try:
                reports, result["provenance"] = artifact(directory, slug, head, trust)
            except Exception:
                # No trusted report. Do not substitute a PR-controlled CI summary.
                pass
        result["coverage"] = coverage(files, reports)
        if hits is not None:
            hits.update(
                {
                    (path, n): reports[path][n]
                    for path, info in files.items()
                    for n in info["added"]
                    if n in reports.get(path, {})
                }
            )
        try:
            sources, partial = neighbors(directory, head, files, cwd)
        except (r.Failure, OSError, ValueError):
            sources, partial = {}, True
        result["groups"] = groups(files, sources, reports)
        if sources:
            result["status"] = (
                "partial"
                if partial
                or files.keys() - sources.keys()
                or any(g["language"] == "other" for g in result["groups"])
                else "indexed"
            )
    except Exception:
        # Never log raw errors, source or filenames from optional evidence.
        pass
    result["fingerprint"] = hashlib.sha256(
        json.dumps([slug, head, result], sort_keys=True).encode()
    ).hexdigest()
    return result
