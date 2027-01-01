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
SOURCE_BUDGET = 4 * r.LIMIT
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
            if mode not in (b"100644", b"100755") or kind != b"blob":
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

    # Only expand the working set for changed files and conventional pairs
    # (foo.go / foo_test.go, foo.ts / foo.spec.ts). When one needs substantial
    # space, unrelated neighbors have less value than a complete pair.
    def family(path):
        return re.sub(r"(?:_test|[.-](?:test|spec))(?=\.[^.]+$)", "", path)

    related = {family(p) for p in files}
    focused = any(
        r.LIMIT < size <= SOURCE_BUDGET and family(p) in related
        for p, (_, size) in candidates.items()
    )
    selected = {}
    budget = SOURCE_BUDGET
    for path in sorted(
        candidates,
        key=lambda p: (
            p not in files,
            not is_test(p),
            candidates[p][1] if focused else 0,
            p,
        ),
    ):
        oid, size = candidates[path]
        if (
            len(selected) >= MAX_FILES
            or size > budget
            or ((focused or size > r.LIMIT) and family(path) not in related)
        ):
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


# Only fixed questions and positions may leave this optional local analysis.
# Do not use an inferred contract as a finding or as a citation.
CHECKS = {
    "fixture": "Vary the fixture input. Does it reach the assertion? Does a fake reject a stale or missing precondition?",
    "self_check": "Both sides of this assertion reference the same identifier. Could it pass even with a broken result?",
    "clock": "Identify the cleanup owner and virtual clock scope before claiming a real delay.",
    "elements": "Count actual literal elements across lines, including multiple expressions per line.",
    "jsx": "A bare JSX prop supplies boolean true. Only expressions need a variable binding.",
    "rounding": "Compute rounding at the minimum input. Check the explicit policy before recommending a fallback that changes a limit.",
    "abort": "Trace the abort reason through the supported runtime and response body. Require evidence before assuming it is lost.",
    "exception": "Trace the exception and ordinary failure separately. Check the observable effect of each. No matching added test reference was seen locally. Verify scope before alleging a gap.",
    "release_source": "Local comparison found a different overlay commit in the sibling README latest refresh. Check whether it must track this pin.",
    "release_asset": "Local comparison found a different asset inventory or digest in the sibling README latest refresh. Verify the release contract.",
}
_EXCEPTION = re.compile(
    r"^(?:if|case|else if)\s+(?:!errors\.Is\(\s*\w+\s*,\s*|err\s*!=\s*)"
    r"(?:\w+\.)?(Err\w+|EOF)\b"
)
_FIXTURE = re.compile(
    r"\b(?:fake\w*|mock\w*|fixture\w*|resourceVersion|uid|precondition\w*)\b", re.I
)


_SELF_CHECK = re.compile(
    r"^(?:expect\(\s*(\w+)\s*\)\.to(?:Be|Equal)\(\s*\1\s*\)"
    r"|(?:self\.)?assertEqual\(\s*(\w+)\s*,\s*\2\s*\))"
)


def release_checks(pin, doc):
    """Compare only an unambiguous, explicitly labelled release section."""

    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs))
        return result

    data = json.loads(pin, object_pairs_hook=unique)
    require(isinstance(data, dict))
    sections = re.split(r"(?m)^## Latest [^\n]{1,80} refresh[ \t]*$", doc)
    if len(sections) != 2:
        return {}
    section = re.split(r"(?m)^#{1,2} ", sections[1], maxsplit=1)[0]
    overlays = re.findall(
        r"\[The overlay\]\([^\n)]{1,512}\)\s+at `([a-f0-9]{40})`", section
    )
    discrepancies = {}
    source = data.get("sourceSha")
    if (
        len(overlays) == 1
        and isinstance(source, str)
        and re.fullmatch("[a-f0-9]{40}", source)
        and overlays[0] != source
    ):
        discrepancies["sourceSha"] = "release_source"

    header = "| Object | Generation | SHA-256 |"
    if section.count(header) != 1:
        return discrepancies
    rows = section.split(header)[1].strip().splitlines()
    if not rows or not re.fullmatch(r"\|(?: *-{3,} *\|){3}", rows[0]):
        return discrepancies
    assets = {}
    for row in rows[1:]:
        if not row.startswith("|"):
            break
        match = re.fullmatch(r"\| `([\w.+-]+)` \| `[0-9]+` \| `([a-f0-9]{64})` \|", row)
        if not match or match[1] in assets:
            return discrepancies
        assets[match[1]] = match[2]
    for key, name in data.items():
        if not key.endswith("Object") or not isinstance(name, str) or not assets:
            continue
        digest = key[:-6] + "Sha256"
        value = data.get(digest)
        if (
            isinstance(value, str)
            and re.fullmatch("[a-f0-9]{64}", value)
            and assets.get(name) != value
        ):
            discrepancies[key if name not in assets else digest] = "release_asset"
    return discrepancies


def refresh_section(directory, oid, budget):
    """Stream the entire history for duplicate headings. Retain one section."""
    section = bytearray()
    active = False

    def line(row):
        nonlocal active
        require(b"\0" not in row)
        if re.match(rb"^#{1,2} ", row):
            active = bool(re.fullmatch(rb"## Latest [^\n]{1,80} refresh[ \t\r]*", row))
            require(not active or not section)
        if active:
            require(len(section) + len(row) + 1 <= budget)
            section.extend(row + b"\n")

    status = r.stream(
        ["git", "--no-replace-objects", "cat-file", "blob", oid],
        line,
        cwd=directory,
        timeout=3,
        line_budget=SOURCE_BUDGET,
        env=dict(r.environment(), GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0"),
    )
    require(status == 0 and section)
    return bytes(section)


def release_pair(directory, head, path, cwd):
    """Use metadata to choose whole files or a focused committed section."""
    require(re.fullmatch("[0-9a-f]{40}", head))
    paths = [path, str(PurePosixPath(path).with_name("README.md"))]
    require(not r.source_paths(paths))
    blobs = []
    budget = SOURCE_BUDGET
    focused = False
    for name in paths:
        entry = git(directory, "ls-tree", "-lz", head, "--", ":(literal)" + name)
        meta, _, actual = entry.partition(b"\t")
        require(actual == name.encode() + b"\0")
        mode, kind, oid, size = meta.split()
        require(mode in (b"100644", b"100755") and kind == b"blob")
        if int(size) <= budget:
            blob = git(directory, "cat-file", "blob", oid.decode())
            require(len(blob) == int(size) and b"\0" not in blob)
        else:
            # The manifest needs complete JSON. History outside the labelled
            # section cannot establish a current pin, so leave it out.
            require(name != path)
            blob = refresh_section(directory, oid.decode(), budget)
            focused = True
        budget -= len(blob)
        blobs.append(blob.decode().replace("\r\n", "\n"))
    r.scan("\n\n".join(blobs), cwd)
    require(
        len(re.findall(r"(?m)^## Latest [^\n]{1,80} refresh[ \t]*$", blobs[1])) == 1
    )
    return release_checks(*blobs), "section" if focused else "whole"


def review_checks(directory, head, parts, cwd, *, coverage=None):
    """Collect transient positions from added lines across selected fragments."""
    matches = {}
    references = set()
    exceptions = {}
    pins = {}
    for _, lines in parts:
        if not isinstance(lines, dict):
            continue
        for key, line in lines.items():
            path, _ = key
            text = line.strip()
            if not text or text.startswith(("//", "#", "/*", "*")):
                continue
            if path == "current.json" or path.endswith("/current.json"):
                if re.match(r'"(?:sourceSha|\w+Object|\w+Sha256)"\s*:', text):
                    pins.setdefault(path, {})[key] = text
                continue
            if is_test(path):
                if _SELF_CHECK.match(text):
                    matches[key] = "self_check"
                    continue
                if path.endswith("_test.go"):
                    references.update(
                        (path.rpartition("/")[0], name)
                        for name in re.findall(r"\b(?:Err\w+|EOF)\b", text)
                    )
                    if "synctest.Test(" in text or "time.Sleep(" in text:
                        matches[key] = "clock"
                        continue
                    if re.search(r"\[\](?:string|int|\[\]byte)\s*\{", text):
                        matches[key] = "elements"
                        continue
                if path.endswith((".jsx", ".tsx")) and re.search(
                    r"<[A-Za-z][\w.]*\s+[a-zA-Z]\w*\s*/?>", text
                ):
                    matches[key] = "jsx"
                elif _FIXTURE.search(text):
                    matches[key] = "fixture"
            elif path.endswith(".go") and (match := _EXCEPTION.match(text)):
                exceptions[key] = (path.rpartition("/")[0], match[1])
            elif path.endswith((".go", ".js", ".ts", ".mjs")):
                if re.search(
                    r"\b(?:math\.Round|Math\.round|strconv\.ParseFloat)\b", text
                ):
                    matches[key] = "rounding"
                elif re.search(
                    r"\b(?:AbortController|AbortSignal|DOMException|json\(\)\.catch)\b",
                    text,
                ):
                    matches[key] = "abort"
    for key, ref in exceptions.items():
        if ref not in references:
            matches[key] = "exception"
    for index, (path, rows) in enumerate(pins.items()):
        try:
            require(index < 2)
            fields, mode = release_pair(directory, head, path, cwd)
        except (r.Failure, OSError, ValueError, RecursionError):
            # Optional context is unavailable. The original patch scans still apply.
            if coverage is not None:
                coverage.append("unavailable")
            continue
        if coverage is not None:
            coverage.append(mode)
        for key, row in rows.items():
            match = re.match(r'"(\w+)"\s*:', row)
            if match and match[1] in fields:
                matches[key] = fields[match[1]]
    return matches


def check_prompt(lines, matches):
    """At most three distinct checks. Do not add anchors or copy repository data."""
    if not matches or not isinstance(lines, dict):
        return "", []
    positions = {}
    anchors = {}
    for key in lines:
        path, n = key
        position = positions.setdefault(path, len(positions) + 1)
        if key in matches:
            anchors.setdefault(matches[key], f"file with additions #{position}, +{n}")
    if not anchors:
        return "", []
    priority = ("release_source", "release_asset", "exception", "self_check")
    tags = sorted(
        anchors, key=lambda t: priority.index(t) if t in priority else len(priority)
    )[:3]
    text = "Local checks (verify before reporting):\n"
    for tag in tags:
        text += f"{anchors[tag]}: {CHECKS[tag]}\n"
    return text, tags
