"""Opt-in, shadow-only TypeSafe System One (Jev) classifier adapter.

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
        "assertions_added",
        "assertions_removed",
        "risks",
        "languages",
        "patch_percent",
        "ci_checks",
        "ci_failed",
        "ci_pending",
    }
)
DEFAULT_THRESHOLDS = {
    "regression": 0.5,
    "resilience": 0.5,
}
QUESTIONS = {
    "depth": {
        "type": "choice",
        "instructions": (
            "What review depth does this pull request warrant based strictly on "
            "its anonymous structural metrics and CI state?"
        ),
        "criteria": {
            "low": (
                "Doc-only, config-comment, or tiny isolated edit (very few lines, "
                "single module, no risk domains, no removed assertions, no failing checks)."
            ),
            "medium": (
                "Bounded behavioral edit in one or two modules with modest churn, "
                "tests present or small blast radius, and no critical risk domains."
            ),
            "high": (
                "Any risk-sensitive domain (access control, persistent state, concurrency, "
                "delivery), broad cross-module change, large single-file churn, removed "
                "assertions, low patch coverage, code changed without tests, or failing CI."
            ),
        },
    },
    "needs_regression": {
        "type": "noul",
        "instructions": (
            "Does this change warrant an independent regression/test-falsification pass? "
            "Answer higher when behavioral code changes without tests or new assertions, "
            "assertions were removed, patch coverage is below 80% or missing on substantial "
            "code, or CI checks failed."
        ),
    },
    "needs_resilience": {
        "type": "noul",
        "instructions": (
            "Does this change warrant an independent resilience pass for concurrency, "
            "isolation, ordering, retries, rollback, or failure handling? Answer higher "
            "when risks include access control, persistent state, concurrency, or delivery, "
            "or when changes span many modules."
        ),
    },
    "risk_score": {
        "type": "score",
        "instructions": "How risky is this change based strictly on structural evidence?",
        "criteria": [
            "Low risk: doc-only or tiny isolated edit with no risk domains or failing checks",
            "Moderate risk: multi-file or single-module behavior change with tests and narrow blast radius",
            "High risk: sensitive domains, broad cross-module scope, removed assertions, or weak/failing checks",
        ],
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


def parse_response(data, *, regression_threshold=0.5, resilience_threshold=0.5):
    """Validate and normalize a TypeSafe System One response."""
    if not isinstance(data, dict):
        raise ValueError("expected JSON object response")
    answers = data.get("answers")
    if not isinstance(answers, dict):
        raise ValueError("missing answers map")

    depth_ans = answers.get("depth")
    if not isinstance(depth_ans, dict) or depth_ans.get("choice") not in DEPTHS:
        raise ValueError("invalid depth choice")
    depth_conf = depth_ans.get("confidence")
    if depth_conf is not None and not _unit_float(depth_conf):
        raise ValueError("invalid depth confidence")

    reg_ans = answers.get("needs_regression")
    if not isinstance(reg_ans, dict) or not _unit_float(reg_ans.get("noul")):
        raise ValueError("invalid needs_regression probability")

    res_ans = answers.get("needs_resilience")
    if not isinstance(res_ans, dict) or not _unit_float(res_ans.get("noul")):
        raise ValueError("invalid needs_resilience probability")

    score_ans = answers.get("risk_score")
    score = score_ans.get("score") if isinstance(score_ans, dict) else None
    if not isinstance(score, (int, float)) or isinstance(score, bool) or not (0 <= score <= 2):
        raise ValueError("invalid risk_score")

    roles = ["correctness"]
    if reg_ans["noul"] >= regression_threshold:
        roles.append("regression")
    if res_ans["noul"] >= resilience_threshold:
        roles.append("resilience")

    return {
        "model": data.get("model"),
        "depth": depth_ans["choice"],
        "depth_confidence": depth_conf,
        "needs_regression": float(reg_ans["noul"]),
        "needs_resilience": float(res_ans["noul"]),
        "risk_score": float(score),
        "roles": roles,
    }


def classify(
    features,
    *,
    api_key,
    model=DEFAULT_MODEL,
    endpoint=ENDPOINT,
    timeout=10,
    regression_threshold=0.5,
    resilience_threshold=0.5,
    opener=urllib.request.urlopen,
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
    with opener(req, **open_kwargs) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    return parse_response(
        raw,
        regression_threshold=regression_threshold,
        resilience_threshold=resilience_threshold,
    )


def calibration_report(root, *, regression_threshold=0.5, resilience_threshold=0.5):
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
