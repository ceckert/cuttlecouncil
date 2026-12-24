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
QUESTIONS = {
    "depth": {
        "type": "choice",
        "instructions": "What review depth does this change warrant?",
        "criteria": {
            "low": "Small, low-risk edit such as docs or isolated typo fix.",
            "medium": "Substantial or multi-file change without major risk signals.",
            "high": "Risk-sensitive, broad, weakly tested, or failing-CI change.",
        },
    },
    "needs_regression": {
        "type": "noul",
        "instructions": "Does this change need an independent regression/test-falsification pass?",
    },
    "needs_resilience": {
        "type": "noul",
        "instructions": "Does this change need a concurrency, isolation, failure, or rollback resilience pass?",
    },
    "risk_score": {
        "type": "score",
        "instructions": "How risky is this change based strictly on structural evidence?",
        "criteria": [
            "Low risk: isolated or documentation-only change",
            "Moderate risk: multi-file behavior change with tests or narrow blast radius",
            "High risk: sensitive domains, broad scope, removed assertions, or weak/failing checks",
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


def parse_response(data):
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
    if reg_ans["noul"] >= 0.5:
        roles.append("regression")
    if res_ans["noul"] >= 0.5:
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
    opener=urllib.request.urlopen,
):
    """Send an opt-in shadow classification request to TypeSafe System One (Jev)."""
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
    return parse_response(raw)
