"""Optional follow-up scope. Keep GitHub's original merge-base line numbering."""

import hashlib
import json
import re
from pathlib import Path

import review as r


def policy(config, repo):
    # Bind the local baseline to the repository, CLI selections and review rules.
    digest = hashlib.sha256(
        json.dumps([config["slugs"][repo], config.get("providers")]).encode()
    )
    for name in (
        "planner.py",
        "review.py",
        "publish.py",
        "followup.py",
        "supervisor.py",
        "routing.py",
    ):
        digest.update(Path(__file__).with_name(name).read_bytes())
    return digest.hexdigest()


def previous(root, job):
    candidates = []
    for path in (root / "jobs").glob(f"{job['repo']}-{job['number']}-*.json"):
        prior = json.loads(path.read_text())
        if (
            prior["head"] != job["head"]
            and prior["kind"] == "review"
            and prior["repo"] == job["repo"]
            and prior["number"] == job["number"]
        ):
            candidates.append(prior)
    candidates.sort(key=lambda j: j["updated"], reverse=True)
    if len(candidates) > 1 and candidates[0]["updated"] == candidates[1]["updated"]:
        return None
    return candidates[0] if candidates else None


def usable(plan):
    return (
        plan["depth"] in ("low", "medium")
        and (plan["ci"]["checks"] or not plan["code_files"])
        and not plan["ci"]["failed"]
        and not plan["ci"]["pending"]
        and not plan["assertions_removed"]
    )


def select(root, config, job, paths, diff, *, preview=False):
    """Return safe-to-display metadata and the full or selected patch."""
    full = dict(mode="full", files=len(paths), full_bytes=len(diff))

    def fallback(reason):
        return dict(full, reason=reason), diff

    if not config.get("incremental") and not preview:
        return fallback("disabled")
    if not usable(job["plan"]):
        return fallback("risk, assertion removal or CI requires full review")
    if len(paths) < 2:
        return fallback("single file")
    try:
        prior = previous(root, job)
        if not prior:
            return fallback("no previous review")
        if (
            prior["status"] not in ("clear", "findings", "posted")
            or prior.get("policy") != job["policy"]
            or prior["scope"]["mode"] != "full"
            or not prior.get("complete")
            or not prior["chunks"]
            or prior["skipped"]
            or len(prior["reviewers"]) != prior["chunks"] * len(prior["plan"]["seats"])
            or not usable(prior["plan"])
            or (prior["plan"]["depth"] == "low" and job["plan"]["depth"] == "medium")
            or any(f["severity"] in ("P0", "P1") for f in prior["findings"])
        ):
            return fallback("need a compatible complete full review")
        old = prior["head"]
        if (
            not re.fullmatch("[0-9a-f]{40}", old)
            or prior["merge_base"] != job["merge_base"]
            or prior["base"] != job["base"]
        ):
            return fallback("base changed or unknown revision")
        directory = config["repos"][job["repo"]]
        r.git("merge-base", "--is-ancestor", old, job["head"], cwd=directory)
        names = r.git(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--name-only",
            "-z",
            old,
            job["head"],
            cwd=directory,
        )
        changed = set(names.decode().split("\0")) - {""}
        revisit = {f["path"] for f in prior["findings"]}
        keep = changed | revisit
        if not changed or not keep < set(paths) or b"Subproject commit " in diff:
            return fallback("no safe subset of current files")

        # Select whole, unambiguous file sections. Never pass user paths as
        # pathspecs, line numbers from the last push, or earlier model prose.
        sections = {}
        for block in re.split(rb"(?=^diff --git )", diff, flags=re.M):
            if not block:
                continue
            header = block.split(b"\n@@ ", 1)[0]
            match = re.search(rb"^\+\+\+ b/([^\n\t]+)\t?$", header, re.M)
            if not match:
                return fallback("missing file header")
            path = match[1].decode()
            if path in sections:
                return fallback("ambiguous file header")
            if path in keep and not re.search(rb"^\+", block[len(header) :], re.M):
                return fallback("no added lines in a selected file")
            sections[path] = block
        if sections.keys() != set(paths):
            return fallback("unmatched file headers")
        subset = b"".join(section for path, section in sections.items() if path in keep)
        result = dict(
            full,
            mode="incremental",
            baseline=old,
            selected_files=len(keep),
            selected_bytes=len(subset),
            previous_finding_files=len(revisit),
        )
        if preview:
            result["selected_paths"] = sorted(keep)
        return result, subset
    except (r.Failure, OSError, KeyError, ValueError, TypeError):
        return fallback("unavailable history or non-linear push")
