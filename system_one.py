"""Opt-in TypeSafe System One (Jev) review planner adapter.

Default off. Never sends repository names, file paths, patch text, or findings.
Only anonymous structural features from the planner/shadow allowlist are sent.
"""

import json
import os
import ssl
import subprocess
import sys
import urllib.request

ENDPOINT = "https://api.typesafe.ai/v1/systemone"
DEFAULT_MODEL = "jev-latest"
DEPTHS = ("low", "medium", "high")
ALLOWED_KEYS = frozenset(
    {
        "files",
        "changed_lines",
        "code_files",
        "test_files",
        "doc_files",
        "modules",
        "max_file_churn",
        "hunks",
        "has_code_without_tests",
        "prod_lines_added",
        "test_lines_added",
        "assertions_added",
        "assertions_removed",
        "skipped_tests_added",
        "error_branches_changed",
        "touches_auth_or_crypto",
        "touches_db_or_migration",
        "touches_billing_or_quota",
        "touches_concurrency_or_retry",
        "touches_infra_or_ci",
        "touches_public_api",
        "is_dependency_bump",
        "risks",
        "languages",
        "patch_percent",
        "ci_checks",
        "ci_failed",
        "ci_pending",
    }
)
DEFAULT_THRESHOLDS = {
    "regression": 0.55,
    "resilience": 0.55,
    "trivial_low": 0.80,
    "high_blast": 1.4,
    "high_domain": 1.2,
}
QUESTIONS = {
    "blast_radius": {
        "type": "score",
        "instructions": "Estimate the blast radius of this change across the codebase.",
        "criteria": [
            "Isolated: doc-only, dependency-only, or tiny single-file edit with no public API change",
            "Module-local: contained behavioral change within one or two modules",
            "Broad: cross-module change, large single-file churn, or public API surface change",
        ],
    },
    "domain_risk": {
        "type": "score",
        "instructions": "Estimate the domain sensitivity based strictly on the boolean risk flags.",
        "criteria": [
            "Low: no auth/crypto, database/migration, billing/quota, concurrency/retry, or infra/CI flags set",
            "Moderate: one sensitive domain flag is true",
            "Critical: multiple sensitive domain flags are true",
        ],
    },
    "test_gap_risk": {
        "type": "noul",
        "instructions": (
            "Did behavioral code change with missing, weak, removed, or skipped tests, "
            "low patch coverage, or failing CI checks?"
        ),
    },
    "concurrency_failure_risk": {
        "type": "noul",
        "instructions": (
            "Does this change touch concurrency, retries, ordering, locking, error branches, "
            "rollback, or state/auth failure handling?"
        ),
    },
    "is_trivial_change": {
        "type": "noul",
        "instructions": (
            "Is this strictly a trivial, low-risk change (doc-only, isolated typo, or clean "
            "dependency bump with zero sensitive domain flags, zero failing checks, and no "
            "public API or behavioral risk)?"
        ),
    },
}


KEYCHAIN_SERVICE = "cuttlecouncil-typesafe"


def read_api_key():
    """Read TypeSafe API key from env or macOS Keychain without logging it."""
    for name in ("TYPESAFE_API_KEY", "SYSTEM_ONE_API_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    if sys.platform == "darwin":
        user = os.environ.get("USER", "")
        if user:
            res = subprocess.run(
                ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", user, "-w"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
    return ""


def build_state(features):
    """Keep only allowlisted anonymous structural features."""
    return {k: v for k, v in features.items() if k in ALLOWED_KEYS}


def build_payload(features, *, model=DEFAULT_MODEL):
    return {
        "model": model,
        "state": build_state(features),
        "questions": QUESTIONS,
    }


def _unit_float(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def _score_float(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 2


def parse_response(
    data,
    *,
    regression_threshold=DEFAULT_THRESHOLDS["regression"],
    resilience_threshold=DEFAULT_THRESHOLDS["resilience"],
    trivial_low_threshold=DEFAULT_THRESHOLDS["trivial_low"],
    high_blast_threshold=DEFAULT_THRESHOLDS["high_blast"],
    high_domain_threshold=DEFAULT_THRESHOLDS["high_domain"],
):
    """Validate atomic Jev answers and derive depth/roles in code."""
    if not isinstance(data, dict):
        raise ValueError("expected JSON object response")
    answers = data.get("answers")
    if not isinstance(answers, dict):
        raise ValueError("missing answers map")

    blast_ans = answers.get("blast_radius")
    blast = blast_ans.get("score") if isinstance(blast_ans, dict) else None
    if not _score_float(blast):
        raise ValueError("invalid blast_radius score")

    domain_ans = answers.get("domain_risk")
    domain = domain_ans.get("score") if isinstance(domain_ans, dict) else None
    if not _score_float(domain):
        raise ValueError("invalid domain_risk score")

    test_ans = answers.get("test_gap_risk")
    if not isinstance(test_ans, dict) or not _unit_float(test_ans.get("noul")):
        raise ValueError("invalid test_gap_risk probability")

    conc_ans = answers.get("concurrency_failure_risk")
    if not isinstance(conc_ans, dict) or not _unit_float(conc_ans.get("noul")):
        raise ValueError("invalid concurrency_failure_risk probability")

    triv_ans = answers.get("is_trivial_change")
    if not isinstance(triv_ans, dict) or not _unit_float(triv_ans.get("noul")):
        raise ValueError("invalid is_trivial_change probability")

    blast = float(blast)
    domain = float(domain)
    test_gap = float(test_ans["noul"])
    conc_risk = float(conc_ans["noul"])
    trivial = float(triv_ans["noul"])

    # Code owns the authority: high-confidence lows stay cheap; uncertainty stays conservative.
    if (
        trivial >= trivial_low_threshold
        and domain < 0.5
        and blast < 0.5
        and test_gap < 0.35
        and conc_risk < 0.35
    ):
        depth = "low"
    elif (
        domain >= high_domain_threshold
        or blast >= high_blast_threshold
        or test_gap >= 0.70
        or conc_risk >= 0.70
    ):
        depth = "high"
    else:
        depth = "medium"

    roles = ["correctness"]
    if test_gap >= regression_threshold:
        roles.append("regression")
    if conc_risk >= resilience_threshold:
        roles.append("resilience")
    if depth == "high" and len(roles) == 1:
        roles.append("regression")

    return {
        "model": data.get("model"),
        "depth": depth,
        "blast_radius": blast,
        "domain_risk": domain,
        "test_gap_risk": test_gap,
        "concurrency_failure_risk": conc_risk,
        "is_trivial_change": trivial,
        "needs_regression": test_gap,
        "needs_resilience": conc_risk,
        "risk_score": round((blast + domain) / 2, 3),
        "roles": roles,
    }


def classify(
    features,
    *,
    api_key,
    model=DEFAULT_MODEL,
    endpoint=ENDPOINT,
    timeout=10,
    regression_threshold=DEFAULT_THRESHOLDS["regression"],
    resilience_threshold=DEFAULT_THRESHOLDS["resilience"],
    trivial_low_threshold=DEFAULT_THRESHOLDS["trivial_low"],
    high_blast_threshold=DEFAULT_THRESHOLDS["high_blast"],
    high_domain_threshold=DEFAULT_THRESHOLDS["high_domain"],
    opener=urllib.request.urlopen,
    calls=None,
):
    """Send a classification request to TypeSafe System One (Jev)."""
    if not api_key or not isinstance(api_key, str):
        raise ValueError("SYSTEM_ONE_API_KEY is required for Jev classification")
    body = json.dumps(build_payload(features, model=model)).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    open_kwargs = {"timeout": timeout}
    if opener is urllib.request.urlopen and os.path.isfile("/etc/ssl/cert.pem"):
        open_kwargs["context"] = ssl.create_default_context(cafile="/etc/ssl/cert.pem")
    if calls is not None:
        calls["jev"] += 1
    with opener(req, **open_kwargs) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    return parse_response(
        raw,
        regression_threshold=regression_threshold,
        resilience_threshold=resilience_threshold,
        trivial_low_threshold=trivial_low_threshold,
        high_blast_threshold=high_blast_threshold,
        high_domain_threshold=high_domain_threshold,
    )


def configured_report(root, config):
    limits = config.get("jev_thresholds") or {}
    return calibration_report(
        root,
        regression_threshold=float(limits.get("regression", DEFAULT_THRESHOLDS["regression"])),
        resilience_threshold=float(limits.get("resilience", DEFAULT_THRESHOLDS["resilience"])),
    )


def calibration_report(
    root, *,
    regression_threshold=DEFAULT_THRESHOLDS["regression"],
    resilience_threshold=DEFAULT_THRESHOLDS["resilience"],
):
    """Aggregate anonymous Jev decision vs outcome stats from job metadata."""
    jobs_dir = root / "jobs"
    total = 0
    fallbacks = {}
    by_depth = {d: {"total": 0, "findings": 0, "clear": 0} for d in DEPTHS}
    scores = []
    reg_high = {"total": 0, "findings": 0}
    res_high = {"total": 0, "findings": 0}
    if jobs_dir.is_dir():
        for path in jobs_dir.glob("*.json"):
            try:
                job = json.loads(path.read_text())
            except Exception:
                continue
            plan = job.get("plan") or {}
            meta = plan.get("classifier") or {}
            backend = meta.get("backend")
            if not backend:
                continue
            if backend != "jev":
                fb = meta.get("fallback") or "other"
                fallbacks[fb] = fallbacks.get(fb, 0) + 1
                continue
            total += 1
            depth = plan.get("depth")
            result = job.get("review_result")
            if depth in by_depth:
                by_depth[depth]["total"] += 1
                if result == "findings":
                    by_depth[depth]["findings"] += 1
                elif result == "clear":
                    by_depth[depth]["clear"] += 1
            if isinstance(meta.get("risk_score"), (int, float)):
                scores.append(float(meta["risk_score"]))
            if isinstance(meta.get("needs_regression"), (int, float)):
                if meta["needs_regression"] >= regression_threshold:
                    reg_high["total"] += 1
                    if result == "findings":
                        reg_high["findings"] += 1
            if isinstance(meta.get("needs_resilience"), (int, float)):
                if meta["needs_resilience"] >= resilience_threshold:
                    res_high["total"] += 1
                    if result == "findings":
                        res_high["findings"] += 1
    return {
        "decisions": total,
        "fallbacks": fallbacks,
        "avg_risk_score": round(sum(scores) / len(scores), 3) if scores else None,
        "by_depth": by_depth,
        "thresholds": {
            "regression": regression_threshold,
            "resilience": resilience_threshold,
        },
        "needs_regression_gte_threshold": reg_high,
        "needs_resilience_gte_threshold": res_high,
    }
