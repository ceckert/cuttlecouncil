"""Deterministic triage. No model, PR code execution, or raw CI text in prompts."""

import re
from pathlib import PurePosixPath

import publish
import review as r
import system_one

TEST = re.compile(
    r"(^|/)(__tests__|tests?|specs?|e2e)/|(^|/)test_|[._-](test|spec)\.|Test\.[a-z]+$",
    re.I,
)
DOC = re.compile(r"\.(mdx?|rst|txt|adoc)$", re.I)
RISKS = {
    "access control": r"auth(?!or(?!ization))|permission|tenant|session|identity|access[_-]?control|policy|oidc|rbac",
    "persistent state": r"migration|transaction|rollback|drop\s+(?:table|column)|delete\s+from|billing|payment|refund",
    "concurrency": r"mutex|semaphore|lock\(|worker|scheduler|queue|retry|(?<!re)lease|compare.and.swap|goroutine",
    "delivery": r"\.github/workflows/|terraform|dockerfile|deploy|\.tf$",
}
ASSERT = re.compile(r"\b(?:assert\w*|expect|require|should|[a-z]\.Fatalf?)\b", re.I)
COVERAGE = re.compile(
    r"\b(?:patch|diff)[ _-]+coverage(?:\*\*)?\s*(?:[:=]|is|of)?\s*[\x60*]*([0-9]{1,3}(?:\.[0-9]+)?)%",
    re.I,
)
ROLES = {
    "correctness": "Trace concrete changed behavior through callers, edge inputs and failures. Check compatibility.",
    "regression": "Independently try to falsify the change. Inspect assertions, vacuous tests and missing boundary cases. Give a reproducing input for a real defect.",
    "resilience": "Trace multiple actors, ordering, isolation, partial failure, retries, rollback and resource lifetime.",
}


def summarize_checks(pages, head=None):
    # The supervisor must never wait on the check that waits for its receipt.
    checks = [
        c
        for page in pages
        for c in page["check_runs"]
        if not (
            head
            and c.get("name") == "CuttleCouncil receipt"
            and (c.get("app") or {}).get("id") == 15368
            and c.get("external_id") == f"cuttlecouncil:v1:{head}"
        )
    ]
    failed = sum(
        c.get("conclusion")
        in ("failure", "timed_out", "action_required", "cancelled", "startup_failure")
        for c in checks
    )
    pending = sum(c.get("conclusion") is None for c in checks)
    coverage = []
    for check in checks:
        output = check.get("output") or {}
        for text in (check.get("name"), output.get("title"), output.get("summary")):
            coverage.extend(
                float(v) for v in COVERAGE.findall(text or "") if float(v) <= 100
            )
    return dict(
        checks=len(checks),
        failed=failed,
        pending=pending,
        patch_percent=min(coverage, default=None),
    )


def ci(slug, head):
    try:
        return summarize_checks(
            publish.api(
                f"repos/{slug}/commits/{head}/check-runs?per_page=100", paginate=True
            ),
            head,
        )
    except (r.Failure, OSError, KeyError, ValueError, TypeError, AttributeError):
        return summarize_checks([])


LANG_MAP = {
    ".go": "go",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".py": "python",
    ".rs": "rust",
    ".tf": "terraform",
    ".tfvars": "terraform",
    ".swift": "swift",
    ".sh": "shell",
    ".bash": "shell",
    ".sql": "sql",
    ".yml": "yaml",
    ".yaml": "yaml",
}


def file_languages(files):
    langs = set()
    for path in files:
        if DOC.search(path):
            langs.add("docs")
        else:
            langs.add(LANG_MAP.get(PurePosixPath(path).suffix.lower(), "other"))
    return sorted(langs)


def assess(stats, diff, checks):
    # A test filename or an assertion is evidence of an edit, never a coverage claim.
    files = {}
    for row in stats.rstrip("\0").split("\0"):
        if row:
            a, d, path = row.split("\t", 2)
            files[path] = int(a) + int(d)
    tests = {p for p in files if TEST.search(p) and not DOC.search(p)}
    code = {p for p in files if p not in tests and not DOC.search(p)}
    docs = len(files) - len(tests) - len(code)
    churn = sum(files.values())
    max_file_churn = max(files.values(), default=0)
    modules = len({PurePosixPath(p).parent for p in code})
    hunks = sum(1 for line in diff.splitlines() if line.startswith("@@ "))
    languages = file_languages(files)
    assertions = removed = 0
    changed = list(code)
    path = None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path = None
        elif path is None and line.startswith(("--- a/", "+++ b/")):
            path = line[6:].rstrip("\t")
        elif path and line.startswith(("+", "-")) and not line.startswith("+++ b/"):
            if path in tests and ASSERT.search(line):
                assertions += line.startswith("+")
                removed += line.startswith("-")
            elif path in code:
                changed.append(line[1:])
    risks = [
        name
        for name, pattern in RISKS.items()
        if re.search(pattern, "\n".join(changed), re.I | re.M)
    ]
    pct = checks["patch_percent"]
    reasons = []
    score = 0
    if risks:
        score += 4 + (len(risks) > 1)
        reasons.extend(risks)
    if churn >= 300 or len(files) >= 12 or modules >= 4:
        score += 3
        reasons.append("broad change")
    elif churn >= 80 or len(files) >= 5:
        score += 1
        reasons.append("multi-file or substantial edit")
    if removed > assertions:
        score += 3
        reasons.append("net assertion removal")
    if code and pct is not None and pct < 80:
        score += 3
        reasons.append("reported patch coverage below 80%")
    elif code and pct is None and not assertions:
        score += 1
        reasons.append("no new assertion detected and patch coverage unknown")
    if checks["failed"]:
        score += 3
        reasons.append("unsuccessful checks")
    if not code and not tests:
        score = min(score, 2)
    depth = (
        "high"
        if score >= 4
        else "medium" if score or churn > 30 or len(files) > 2 else "low"
    )
    roles = ["correctness"]
    if score >= 4:
        roles.append(
            "regression"
            if removed
            or not assertions
            or checks["failed"]
            or (pct is not None and pct < 80)
            else "resilience"
        )
    if score >= 8:
        roles.append("resilience" if roles[-1] == "regression" else "regression")

    return dict(
        depth=depth,
        seats=make_seats(roles, depth),
        reasons=reasons,
        files=len(files),
        changed_lines=churn,
        code_files=len(code),
        test_files=len(tests),
        doc_files=docs,
        modules=modules,
        max_file_churn=max_file_churn,
        hunks=hunks,
        languages=languages,
        assertions_added=assertions,
        assertions_removed=removed,
        ci=checks,
    )


def make_seats(roles, depth):
    def seat(role):
        preferred = {"low": "agy", "medium": None, "high": "codex"}[depth]
        if role == "regression":
            preferred = "claude"
        elif role == "resilience":
            preferred = "agy" if len(roles) == 3 else "claude"
        return dict(role=role, preferred=preferred)

    return [seat(role) for role in roles]


def jev_features(plan):
    """Build anonymous allowlisted features from a planner result."""
    ci = plan["ci"]
    return {
        "files": plan["files"],
        "changed_lines": plan["changed_lines"],
        "code_files": plan["code_files"],
        "test_files": plan["test_files"],
        "doc_files": plan.get("doc_files", 0),
        "modules": plan.get("modules", 0),
        "max_file_churn": plan.get("max_file_churn", 0),
        "hunks": plan.get("hunks", 0),
        "has_code_without_tests": bool(plan["code_files"] and not plan["test_files"]),
        "assertions_added": plan["assertions_added"],
        "assertions_removed": plan["assertions_removed"],
        "risks": [item for item in plan["reasons"] if item in RISKS],
        "languages": list(plan.get("languages", [])),
        "patch_percent": ci["patch_percent"],
        "ci_checks": ci["checks"],
        "ci_failed": ci["failed"],
        "ci_pending": ci["pending"],
    }


def apply_jev(plan, *, api_key=None, timeout=10, thresholds=None, classify=None):
    """Use TypeSafe Jev to set depth and seats, falling back cleanly on error."""
    key = api_key if api_key is not None else system_one.read_api_key()
    if not key:
        return dict(plan, classifier=dict(backend="heuristic", fallback="no_key"))
    limits = thresholds or {}
    reg_t = float(limits.get("regression", 0.5))
    res_t = float(limits.get("resilience", 0.5))
    fn = classify or system_one.classify
    try:
        if classify is None:
            pred = fn(
                jev_features(plan),
                api_key=key,
                timeout=timeout,
                regression_threshold=reg_t,
                resilience_threshold=res_t,
            )
        else:
            pred = fn(jev_features(plan), api_key=key, timeout=timeout)
    except Exception:
        return dict(plan, classifier=dict(backend="heuristic", fallback="jev_error"))
    return dict(
        plan,
        depth=pred["depth"],
        seats=make_seats(pred["roles"], pred["depth"]),
        reasons=list(plan["reasons"]) + ["jev:" + pred["model"]],
        classifier=dict(
            backend="jev",
            model=pred["model"],
            depth_confidence=pred.get("depth_confidence"),
            needs_regression=pred["needs_regression"],
            needs_resilience=pred["needs_resilience"],
            risk_score=pred["risk_score"],
        ),
    )


def plan(base, head, slug, *, repo=None):
    opts = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color"]
    stats = r.git(*opts, "--numstat", "-z", base, head, cwd=repo).decode()
    if any(line.startswith("-\t") for line in stats.split("\0")):
        raise r.Failure("binary patch")
    diff = r.git(
        *opts, "--unified=0", "--src-prefix=a/", "--dst-prefix=b/", base, head, cwd=repo
    )
    if len(diff) > 4 * r.LIMIT:
        raise r.Failure("oversized patch")
    return assess(stats, diff.decode(), ci(slug, head))


def instruction(plan, seat):
    ci = plan["ci"]
    pct = ci["patch_percent"]
    coverage = "unknown" if pct is None else f"{pct}% reported"
    return (
        f"Review depth {plan['depth']}. {ROLES[seat['role']]}\n"
        f"Across this PR: {plan['files']} files, {plan['changed_lines']} lines changed, "
        f"{plan['test_files']} test files changed. Patch coverage {coverage}. "
        f"Unsuccessful checks observed: {ci['failed']}. "
        "You may see only one part. Do not infer missing tests or blame the PR from check status alone.\n"
    )
