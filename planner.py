"""Rule-based triage with an optional Jev classifier for live reviews."""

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
    "correctness": "Trace concrete changed behavior through callers, edge inputs and failures. Check compatibility. For independent UI flags, test simultaneous states for hidden messages or blocked actions.",
    "regression": "Independently try to falsify the change. Inspect assertions, vacuous tests and missing boundary cases. Test interruption between a durable write and its completion marker, then retry. Give a reproducing input for a real defect.",
    "resilience": "Trace multiple actors, ordering, isolation, partial failure, retries, rollback and resource lifetime. Pause after a write, change intent in another operation, resume the stale writer and check every affected resource. Check recovery if interrupted before recording completion.",
}


def receipt(c, head):
    return (
        head
        and c.get("name") == "CuttleCouncil receipt"
        and (c.get("app") or {}).get("id") == 15368
        and c.get("external_id") == f"cuttlecouncil:v1:{head}"
    )


def summarize_checks(pages, head=None):
    # The supervisor must never wait on the check that waits for its receipt.
    checks = [c for page in pages for c in page["check_runs"] if not receipt(c, head)]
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


_FOLLOWUP_CHECKS = """
query($owner:String!,$name:String!,$old:GitObjectID!,$new:GitObjectID!) {
  repository(owner:$owner,name:$name) {
    nameWithOwner
    old:object(oid:$old) { ...results }
    new:object(oid:$new) { ...results }
  }
}
fragment results on Commit {
  oid statusCheckRollup { contexts(first:100) {
    pageInfo { hasNextPage }
    nodes { __typename
      ... on StatusContext { state }
      ... on CheckRun {
        name status conclusion externalId title summary checkSuite { app { databaseId } }
      }
    }
  } }
}
"""


def _refresh_state(node, record):
    """Require a complete, successful rollup for exactly the planned revision."""
    if node["oid"] != record["head"]:
        return "unavailable"
    connection = node["statusCheckRollup"]["contexts"]
    if connection["pageInfo"]["hasNextPage"] is not False:
        return "unavailable"
    runs = []
    pending = False
    for entry in connection["nodes"]:
        if entry["__typename"] == "StatusContext":
            if entry["state"] == "PENDING":
                pending = True
            elif entry["state"] != "SUCCESS":
                return "failed"
            continue
        if entry["__typename"] != "CheckRun":
            return "unavailable"
        app = (entry.get("checkSuite") or {}).get("app") or {}
        run = dict(
            name=entry["name"],
            external_id=entry.get("externalId"),
            app=dict(id=app.get("databaseId")),
            output=dict(title=entry.get("title"), summary=entry.get("summary")),
        )
        if receipt(run, record["head"]):
            continue
        if entry["status"] != "COMPLETED":
            pending = True
        elif entry["conclusion"] not in ("SUCCESS", "NEUTRAL", "SKIPPED"):
            return "failed"
        runs.append(dict(run, conclusion=entry.get("conclusion")))
    if pending:
        return "pending"
    original = record["plan"]["ci"]
    if len(runs) < original["checks"] or not any(
        c["conclusion"] == "SUCCESS" for c in runs
    ):
        return "unavailable"
    coverage = summarize_checks([dict(check_runs=runs)])["patch_percent"]
    if coverage != original["patch_percent"] or (
        coverage is not None and coverage < 80
    ):
        return "coverage_changed"
    return "passed"


def refresh_pair(slug, prior, job):
    """One read for both commits. Never infer CI success from the feedback ledger."""
    try:
        owner, name = slug.split("/")
        data = publish._graphql(
            _FOLLOWUP_CHECKS,
            dict(owner=owner, name=name, old=prior["head"], new=job["head"]),
            5,
        )
        repo = data["repository"]
        if repo["nameWithOwner"] != slug:
            return "unavailable"
        states = (_refresh_state(repo["old"], prior), _refresh_state(repo["new"], job))
        return next(
            (
                s
                for s in ("failed", "unavailable", "coverage_changed", "pending")
                if s in states
            ),
            "passed",
        )
    except (r.Failure, OSError, KeyError, ValueError, TypeError, AttributeError):
        return "unavailable"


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


AUTH_CRYPTO_RE = re.compile(
    r"auth(?!or(?!ization))|permission|tenant|session|identity|access[_-]?control|policy|oidc|rbac|crypto|hmac|jwt|secret|token|oauth",
    re.I,
)
DB_MIGRATION_RE = re.compile(
    r"migration|schema|alter\s+table|drop\s+(?:table|column)|delete\s+from|transaction|rollback|firestore\.rules|sql",
    re.I,
)
BILLING_QUOTA_RE = re.compile(
    r"billing|payment|refund|invoice|charge|stripe|quota|credit|subscription",
    re.I,
)
CONCURRENCY_RETRY_RE = re.compile(
    r"mutex|semaphore|lock\(|worker|scheduler|queue|retry|(?<!re)lease|compare.and.swap|goroutine|async|await|backoff|idempoten",
    re.I,
)
INFRA_CI_RE = re.compile(
    r"(?:^|/)\.github/workflows/|terraform|dockerfile|deploy|\.tf$|k8s|helm",
    re.I,
)
PUBLIC_API_RE = re.compile(
    r"^(?:export\s+|func\s+[A-Z]|type\s+[A-Z]|class\s+[A-Z]|def\s+[a-zA-Z][a-zA-Z0-9_]*\()",
    re.M,
)
DEP_FILE_RE = re.compile(
    r"(?:^|/)(?:package(?:-lock)?\.json|pnpm-lock\.yaml|yarn\.lock|go\.(?:mod|sum)|requirements[^/]*\.txt|pyproject\.toml|Cargo\.(?:toml|lock)|Package\.resolved)$",
    re.I,
)
SKIP_TEST_RE = re.compile(
    r"\b(?:skip|pytest\.mark\.skip|it\.skip|test\.skip|describe\.skip|t\.Skip|xunit\.skip)\b",
    re.I,
)
ERROR_BRANCH_RE = re.compile(
    r"\b(?:if\s+err\s*!=|except\b|catch\s*\(|return\s+err\b|raise\s+|throw\s+)\b",
)


def file_languages(files):
    langs = set()
    for path in files:
        if DOC.search(path):
            langs.add("docs")
        else:
            langs.add(LANG_MAP.get(PurePosixPath(path).suffix.lower(), "other"))
    return sorted(langs)


def diff_signals(files, code, tests, diff):
    """Extract anonymous boolean/numeric diff-shape signals locally."""
    prod_added = 0
    test_added = 0
    skipped_tests_added = 0
    error_branches = 0
    code_changed = []
    path = None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path = None
        elif path is None and line.startswith(("--- a/", "+++ b/")):
            path = line[6:].rstrip("\t")
        elif path and line.startswith("+") and not line.startswith("+++ b/"):
            body = line[1:]
            if path in tests:
                test_added += 1
                if SKIP_TEST_RE.search(body):
                    skipped_tests_added += 1
            elif path in code:
                prod_added += 1
                code_changed.append(body)
                if ERROR_BRANCH_RE.search(body):
                    error_branches += 1
    code_text = "\n".join(code_changed)
    all_paths = "\n".join(files)
    is_dep = bool(files) and all(DEP_FILE_RE.search(p) for p in files)
    return dict(
        prod_lines_added=prod_added,
        test_lines_added=test_added,
        skipped_tests_added=skipped_tests_added,
        error_branches_changed=error_branches,
        touches_auth_or_crypto=bool(AUTH_CRYPTO_RE.search(code_text) or AUTH_CRYPTO_RE.search(all_paths)),
        touches_db_or_migration=bool(DB_MIGRATION_RE.search(code_text) or DB_MIGRATION_RE.search(all_paths)),
        touches_billing_or_quota=bool(BILLING_QUOTA_RE.search(code_text) or BILLING_QUOTA_RE.search(all_paths)),
        touches_concurrency_or_retry=bool(CONCURRENCY_RETRY_RE.search(code_text)),
        touches_infra_or_ci=bool(INFRA_CI_RE.search(all_paths)),
        touches_public_api=bool(PUBLIC_API_RE.search(code_text)),
        is_dependency_bump=is_dep,
    )


def assess(stats, diff, checks):
    # A test filename or an assertion is evidence of an edit, never a coverage claim.
    files = {}
    for row in stats.rstrip("\0").split("\0"):
        if row:
            a, d, path = row.split("\t", 2)
            files[path] = int(a) + int(d)
    tests = {p for p in files if TEST.search(p) and not DOC.search(p)}
    code = {p for p in files if p not in tests and not DOC.search(p)}
    churn = sum(files.values())
    modules = len({PurePosixPath(p).parent for p in code})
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


def jev_features(plan, *, stats=None, diff=None):
    """Build anonymous allowlisted features without polluting plan reuse keys."""
    ci = plan["ci"]
    files = {}
    if stats:
        for row in stats.rstrip("\0").split("\0"):
            if row:
                a, d, path = row.split("\t", 2)
                files[path] = int(a) + int(d)
    tests = {p for p in files if TEST.search(p) and not DOC.search(p)}
    code = {p for p in files if p not in tests and not DOC.search(p)}
    docs = len(files) - len(tests) - len(code)
    modules = len({PurePosixPath(p).parent for p in code})
    max_file_churn = max(files.values(), default=0)
    hunks = sum(1 for line in (diff or "").splitlines() if line.startswith("@@ "))
    languages = file_languages(files) if files else list(plan.get("languages", []))
    sig = diff_signals(files, code, tests, diff or "") if diff is not None else (plan.get("signals") or {})
    return {
        "files": plan["files"],
        "changed_lines": plan["changed_lines"],
        "code_files": plan["code_files"],
        "test_files": plan["test_files"],
        "doc_files": docs if files else plan.get("doc_files", 0),
        "modules": modules if files else plan.get("modules", 0),
        "max_file_churn": max_file_churn if files else plan.get("max_file_churn", 0),
        "hunks": hunks if diff is not None else plan.get("hunks", 0),
        "has_code_without_tests": bool(plan["code_files"] and not plan["test_files"]),
        "prod_lines_added": sig.get("prod_lines_added", 0),
        "test_lines_added": sig.get("test_lines_added", 0),
        "assertions_added": plan["assertions_added"],
        "assertions_removed": plan["assertions_removed"],
        "skipped_tests_added": sig.get("skipped_tests_added", 0),
        "error_branches_changed": sig.get("error_branches_changed", 0),
        "touches_auth_or_crypto": bool(sig.get("touches_auth_or_crypto", False)),
        "touches_db_or_migration": bool(sig.get("touches_db_or_migration", False)),
        "touches_billing_or_quota": bool(sig.get("touches_billing_or_quota", False)),
        "touches_concurrency_or_retry": bool(sig.get("touches_concurrency_or_retry", False)),
        "touches_infra_or_ci": bool(sig.get("touches_infra_or_ci", False)),
        "touches_public_api": bool(sig.get("touches_public_api", False)),
        "is_dependency_bump": bool(sig.get("is_dependency_bump", False)),
        "risks": [item for item in plan["reasons"] if item in RISKS],
        "languages": languages,
        "patch_percent": ci["patch_percent"],
        "ci_checks": ci["checks"],
        "ci_failed": ci["failed"],
        "ci_pending": ci["pending"],
    }


def apply_jev(
    plan, *, stats=None, diff=None, api_key=None, timeout=10, thresholds=None,
    classify=None, calls=None,
):
    """Use TypeSafe Jev to set depth and seats, falling back cleanly on error."""
    key = api_key if api_key is not None else system_one.read_api_key()
    if not key:
        return dict(plan, classifier=dict(backend="heuristic", fallback="no_key"))
    limits = thresholds or {}
    fn = classify or system_one.classify
    features = jev_features(plan, stats=stats, diff=diff)
    try:
        if classify is None:
            pred = fn(
                features,
                api_key=key,
                timeout=timeout,
                calls=calls,
                regression_threshold=float(
                    limits.get("regression", system_one.DEFAULT_THRESHOLDS["regression"])
                ),
                resilience_threshold=float(
                    limits.get("resilience", system_one.DEFAULT_THRESHOLDS["resilience"])
                ),
                trivial_low_threshold=float(
                    limits.get("trivial_low", system_one.DEFAULT_THRESHOLDS["trivial_low"])
                ),
                high_blast_threshold=float(
                    limits.get("high_blast", system_one.DEFAULT_THRESHOLDS["high_blast"])
                ),
                high_domain_threshold=float(
                    limits.get("high_domain", system_one.DEFAULT_THRESHOLDS["high_domain"])
                ),
            )
        else:
            pred = fn(features, api_key=key, timeout=timeout)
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
            blast_radius=pred.get("blast_radius"),
            domain_risk=pred.get("domain_risk"),
            test_gap_risk=pred.get("test_gap_risk"),
            concurrency_failure_risk=pred.get("concurrency_failure_risk"),
            is_trivial_change=pred.get("is_trivial_change"),
            needs_regression=pred["needs_regression"],
            needs_resilience=pred["needs_resilience"],
            risk_score=pred["risk_score"],
        ),
    )


def read_patch(base, head, *, repo=None, git=None, large=False):
    git = git or r.git
    opts = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color"]
    stats = git(*opts, "--numstat", "-z", base, head, cwd=repo).decode()
    diff = git(
        *opts, "--unified=0", "--src-prefix=a/", "--dst-prefix=b/", base, head, cwd=repo
    )
    r.check_patch_size(diff, large=large)
    rows = stats.split("\0")
    binary = {row[4:] for row in rows if row.startswith("-\t-\t")}
    if binary:
        if binary != r.binary_deletions(diff):
            raise r.Failure("binary patch")
        # Count the affected paths, but don't invent line churn for deleted blobs.
        stats = "\0".join(
            "0\t0\t" + row[4:] if row.startswith("-\t-\t") else row for row in rows
        )
    return stats, diff.decode()


def plan(base, head, slug, *, repo=None, large=False):
    stats, diff = read_patch(base, head, repo=repo, large=large)
    return assess(stats, diff, ci(slug, head))


def instruction(plan, seat):
    ci = plan["ci"]
    pct = ci["patch_percent"]
    coverage = "unknown" if pct is None else f"{pct}% reported"
    test_hint = ""
    if plan["test_files"] and seat["role"] == "correctness":
        test_hint = (
            "For changed tests, trace whether inputs reach the asserted branch and fakes "
            "enforce the contract. Verify actual elements and clock semantics before flagging.\n"
        )
    return (
        f"Review depth {plan['depth']}. {ROLES[seat['role']]}\n"
        f"Across this PR: {plan['files']} files, {plan['changed_lines']} lines changed, "
        f"{plan['test_files']} test files changed. Patch coverage {coverage}. "
        f"Unsuccessful checks observed: {ci['failed']}. "
        "You may see only one part. Do not infer missing tests or blame the PR from check status alone.\n"
        f"{test_hint}"
    )
