"""Optional follow-up scope. Keep GitHub's original merge-base line numbering."""

import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath

import judgments
import planner
import review as r


def policy(config, repo):
    # Bind the local baseline to the repository, CLI selections and review rules.
    trust = config.get("coverage")
    digest = hashlib.sha256(
        json.dumps(
            [
                config["slugs"][repo],
                config.get("providers"),
                trust.get(config["slugs"][repo]) if isinstance(trust, dict) else None,
            ],
            sort_keys=True,
        ).encode()
    )
    for name in (
        "planner.py",
        "context_index.py",
        "review.py",
        "publish.py",
        "followup.py",
        "judgments.py",
        "supervisor.py",
        "routing.py",
        "replanning.py",
    ):
        digest.update(Path(__file__).with_name(name).read_bytes())
    return digest.hexdigest()


def unstarted(prior):
    """Only skip a bare queue entry retired before inspection or inference."""
    return (
        prior.get("status") == "superseded"
        and set(prior)
        == {"kind", "repo", "number", "head", "base", "updated", "status", "seconds"}
        and isinstance(prior["seconds"], dict)
        and set(prior["seconds"]) == {"queue"}
    )


def previous(root, job):
    candidates = []
    for path in (root / "jobs").glob(f"{job['repo']}-{job['number']}-*.json"):
        prior = json.loads(path.read_text())
        if (
            prior["head"] != job["head"]
            and prior["kind"] == "review"
            and prior["repo"] == job["repo"]
            and prior["number"] == job["number"]
            and not unstarted(prior)
        ):
            candidates.append(prior)
    candidates.sort(key=lambda j: j["updated"], reverse=True)
    if len(candidates) > 1 and candidates[0]["updated"] == candidates[1]["updated"]:
        return None
    return candidates[0] if candidates else None


def usable(plan, refresh=None):
    return (
        plan["depth"] in ("low", "medium")
        and (plan["ci"]["checks"] or not plan["code_files"])
        and not plan["ci"]["failed"]
        and (not plan["ci"]["pending"] or refresh is not None)
        and not plan["assertions_removed"]
    )


def finding_paths(prior):
    paths = set()
    for item in prior["findings"]:
        paths.add(item["path"])
        if "related" in item:
            paths.add(item["related"]["path"])
    return paths


def broad(plan, refresh=None):
    ci = plan["ci"]
    return (
        plan["depth"] == "high"
        and "broad change" in plan["reasons"]
        and not set(plan["reasons"]).intersection(planner.RISKS)
        and not plan["assertions_removed"]
        and ci["checks"] > 0
        and not ci["failed"]
        and (not ci["pending"] or refresh is not None)
        and (ci["patch_percent"] is None or ci["patch_percent"] >= 80)
    )


def minor_findings(root, prior):
    """Check original attempt IDs and all locations, including grouped findings."""
    reported = set()
    for item in prior["findings"]:
        for claim in (item, item.get("related")):
            if claim is not None:
                if claim["severity"] not in ("P2", "P3"):
                    return False
                reported.add((claim["path"], claim["line"]))
    original = set()
    for run in prior["passes"]:
        for claim in judgments.original_answer(root, run, require_verified=True):
            if claim["severity"] not in ("P2", "P3"):
                return False
            original.add((claim["path"], claim["line"]))
    return reported == original and bool(original)


def quiet_subset(
    config, job, prior, directory, paths, changed, full, refresh=None, *, root=None
):
    """Bounded non-production push after a fresh broad review."""
    flagged = bool(prior["findings"])
    if (
        not broad(prior["plan"], refresh)
        or prior["plan"]["seats"] != job["plan"]["seats"]
        or prior["focus"] != job["focus"]
        or prior["review_result"] != ("findings" if flagged else "clear")
        or (flagged and prior["status"] not in ("posted", "findings"))
        or len(changed) > 3
        or not changed
        or not changed < set(paths)
        or any(
            {
                "source_approval",
                "one_time_inspection",
                "security",
                "error",
                "evidence_retry",
                "operator_retry",
                "citation_abstention",
            }
            & row.keys()
            for row in (job, prior)
        )
    ):
        return None
    expected = [
        (i, seat["role"])
        for i in range(1, prior["chunks"] + 1)
        for seat in job["plan"]["seats"]
    ]
    passes = prior["passes"]
    if (
        [(p["chunk"], p["role"]) for p in passes] != expected
        or [p["provider"] for p in passes] != prior["reviewers"]
        or len({p["id"] for p in passes}) != len(expected)
        or any(
            p["verified"] is not True
            or not re.fullmatch("[0-9a-f]{64}", p["id"])
            or p["cached"] is not False
            or (not flagged and p["observations"])
            or p["provider"] not in config["providers"]
            for p in passes
        )
    ):
        return None
    docs = all(path.lower().endswith(".md") for path in changed)
    tests = all(
        planner.TEST.search(path) and not planner.DOC.search(path) for path in changed
    )
    if not (docs or tests):
        return None

    def local_git(*args, cwd):
        return r.run(
            ["git", *args],
            cwd=cwd,
            env=dict(os.environ, GIT_NO_LAZY_FETCH="1"),
            timeout=1,
        )[0]

    stats, patch = planner.read_patch(
        prior["head"], job["head"], repo=directory, git=local_git
    )
    delta = planner.assess(stats, patch, job["plan"]["ci"])
    full.update(delta_lines=delta["changed_lines"], delta_files=delta["files"])
    edits = "\n".join(
        line[1:] for line in patch.splitlines() if line.startswith(("+", "-"))
    )
    if (
        not 0 < delta["changed_lines"] < 80
        or delta["files"] != len(changed)
        or any(
            re.search(pattern, edits, re.I | re.M) for pattern in planner.RISKS.values()
        )
        or re.search(
            r"^(?:new file|deleted file|old mode|new mode|Binary files |[-+]Subproject commit )",
            patch,
            re.M,
        )
        or any(planner.DEP_FILE_RE.search(p) for p in changed)
    ):
        return None
    if flagged and (root is None or not minor_findings(root, prior)):
        return None
    revisit = finding_paths(prior)
    if docs and all(planner.DOC.search(p) for p in revisit):
        full["strategy"] = "small_docs"
        return changed | revisit
    if tests and (
        any(row.split("\t", 2)[1] != "0" for row in stats.rstrip("\0").split("\0"))
        or not delta["assertions_added"]
        or planner.SKIP_TEST_RE.search(edits)
        or planner.ERROR_BRANCH_RE.search(edits)
    ):
        return None
    # Keep all implementation and adjacent tests. Only omit other test directories and docs.
    full["strategy"] = "small_docs" if docs else "add_tests"
    parents = {PurePosixPath(p).parent for p in changed | revisit}
    return changed | revisit | {
        p
        for p in paths
        if not planner.DOC.search(p)
        and (not planner.TEST.search(p) or PurePosixPath(p).parent in parents)
    }


def pending(job, prior):
    return any(record["plan"]["ci"]["pending"] for record in (job, prior))


def select(root, config, job, paths, diff, *, preview=False, refresh=None):
    """Return safe-to-display metadata and the full or selected patch."""
    full = dict(mode="full", files=len(paths), full_bytes=len(diff))

    def fallback(reason):
        return dict(full, reason=reason), diff

    if not config.get("incremental") and not preview:
        return fallback("disabled")
    wide = broad(job["plan"], refresh)
    if not wide and not usable(job["plan"], refresh):
        return fallback("risk, assertion removal or CI requires full review")
    if len(paths) < 2:
        return fallback("single file")
    try:
        prior = previous(root, job)
        if not prior:
            return fallback("no previous review")
        if (
            prior["status"] not in ("clear", "findings", "posted")
            or prior.get("reuse")
            or prior.get("policy") != job["policy"]
            or prior["scope"]["mode"] != "full"
            or not prior.get("complete")
            or not prior["chunks"]
            or prior["skipped"]
            or len(prior["reviewers"]) != prior["chunks"] * len(prior["plan"]["seats"])
            or (not wide and not usable(prior["plan"], refresh))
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
        revisit = finding_paths(prior)
        keep = changed | revisit
        if wide:
            keep = quiet_subset(
                config, job, prior, directory, paths, changed, full, refresh, root=root
            )
            if not keep:
                return fallback("broad review requires full coverage")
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
        if pending(job, prior) and (refresh is None or not refresh(prior)):
            return fallback("repeat checks still pending or not confirmed")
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
    except (r.Failure, OSError, KeyError, ValueError, TypeError, AttributeError):
        return fallback("unavailable history or non-linear push")


def repeat_focus(config, job, prior, lines, delta):
    """Point both reviewers at recent edits without reducing a full review."""
    if (
        not config.get("incremental")
        or not delta
        or not prior
        or job["scope"]["mode"] != "full"
        or job["plan"]["depth"] != "high"
        or job["chunks"] != 1
        or prior.get("status") not in ("clear", "findings", "posted")
        or prior.get("complete") is not True
        or not isinstance(prior.get("scope"), dict)
        or prior["scope"].get("mode") != "full"
        or any(prior.get(k) != job[k] for k in ("base", "merge_base", "policy"))
    ):
        return ""
    # Reuse only the numbered intersection of the local head delta and
    # current evidence anchors. Never quote old findings, paths or source.
    positions = {}
    ranges = []
    for path, n in lines:
        index = positions.setdefault(path, len(positions) + 1)
        if (path, n) not in delta:
            continue
        if ranges and ranges[-1][0] == index and ranges[-1][2] == n - 1:
            ranges[-1] = (index, ranges[-1][1], n)
        elif len(ranges) < 6:
            ranges.append((index, n, n))
        else:
            break
    if not ranges:
        return ""
    job["scope"]["repeat_ranges"] = len(ranges)
    targets = ", ".join(
        f"#{index} +{start}" + (f"–{end}" if end != start else "")
        for index, start, end in ranges
    )
    return (
        "Recent edits (files numbered by first added line): " + targets
        + ". Trace their interactions first, then check the whole patch. "
        "Do not assume earlier issues were fixed.\n"
    )


def chunk_plan(plan):
    """Use stable whole-PR size bands only in the multi-chunk prompt."""
    lines = plan["changed_lines"]
    if lines < 300:
        return plan
    return dict(plan, changed_lines="300+")


def context_signature(record):
    context = record["context"]
    groups = [
        {k: v for k, v in group.items() if k != "changed_lines"}
        for group in context["groups"]
    ]
    return context["version"], context["status"], context["coverage"], groups


def valid_reuse(prior):
    """Reused panels cannot be replayed again. Other original panels can."""
    if "reuse" not in prior:
        return True
    info = prior["reuse"]
    chunks = info["chunks"]
    return (
        isinstance(chunks, list)
        and chunks
        and re.fullmatch("[0-9a-f]{40}", info["baseline"])
        and all(type(i) is int and 1 <= i <= prior["chunks"] for i in chunks)
        and len(chunks) == len(set(chunks))
        and info["passes"] == len(chunks) * len(prior["plan"]["seats"])
        and all(p["cached"] is (p["chunk"] in chunks) for p in prior["passes"])
    )


def compatible_panel(config, job, prior, *, recheck=False):
    """Shared minimum requirements before comparing plans and Git objects."""
    if not prior or prior["status"] not in ("clear", "posted", "findings"):
        return False
    for record in (prior, job):
        ci = record["plan"]["ci"]
        if (
            record["scope"]["mode"] != "full"
            or not ci["checks"]
            or ci["failed"]
            or (ci["pending"] and not recheck)
            or record["plan"]["assertions_removed"]
            or not re.fullmatch("[0-9a-f]{40}", record["head"])
            or {
                "source_approval",
                "one_time_inspection",
                "security",
                "error",
                "evidence_retry",
                "operator_retry",
            }
            & record.keys()
        ):
            return False
    if (
        prior["complete"] is not True
        or type(prior.get("chunks")) is not int
        or prior["chunks"] < 2
        or prior["skipped"]
        or not valid_reuse(prior)
        or prior["review_result"] not in ("clear", "findings")
        or any(f["severity"] in ("P0", "P1") for f in prior["findings"])
        or not all(
            prior[k] == job[k]
            for k in (
                "repo",
                "number",
                "base",
                "merge_base",
                "policy",
                "focus",
            )
        )
        or context_signature(prior) != context_signature(job)
    ):
        return False
    expected = [
        (i, seat["role"])
        for i in range(1, prior["chunks"] + 1)
        for seat in job["plan"]["seats"]
    ]
    passes = prior["passes"]
    if (
        [(p["chunk"], p["role"]) for p in passes] != expected
        or [p["provider"] for p in passes] != prior["reviewers"]
        or len({p["id"] for p in passes}) != len(expected)
        or any(
            p["verified"] is not True
            or p["provider"] not in config["providers"]
            or not re.fullmatch("[0-9a-f]{64}", p["id"])
            for p in passes
        )
    ):
        return False
    return True


def reusable_baseline(root, config, job, *, refresh=None):
    """A full, current, successful panel is the only source of extra hits."""
    if (
        not config.get("incremental")
        or type(job.get("chunks")) is not int
        or job["chunks"] < 2
    ):
        return None
    try:
        prior = previous(root, job)
        if not compatible_panel(config, job, prior, recheck=refresh is not None):
            return None

        def comparable(record):
            plan = chunk_plan(record["plan"])
            return dict(plan, ci=dict(plan["ci"], pending=0))

        if comparable(prior) != comparable(job):
            return None
        directory = config["repos"][job["repo"]]
        old, new = prior["head"], job["head"]
        r.git("merge-base", "--is-ancestor", old, new, cwd=directory)
        names = r.git(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--name-only",
            "-z",
            old,
            new,
            cwd=directory,
        )
        changed = set(names.decode().split("\0")) - {""}
        revisit = finding_paths(prior)
        if changed:
            if pending(job, prior) and (refresh is None or not refresh(prior)):
                return None
            return prior, changed | revisit
    except (r.Failure, OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None


def unchanged_panels(baseline, index, prompt, anchors):
    """Return candidate clean panels (current index first) for unchanged files."""
    if not baseline or not anchors:
        return []
    prior, excluded = baseline
    paths = {path for path, _ in anchors}
    # Reject quoted, deleted, mode-only or ambiguous file sections.
    headers = [line for line in prompt.split("\n") if line.startswith("diff --git ")]
    if (
        paths & excluded
        or len(headers) != len(paths)
        or set(headers) != {f"diff --git a/{p} b/{p}" for p in paths}
    ):
        return []
    chunk_ids = sorted({p["chunk"] for p in prior["passes"]})
    ordered = ([index] if index in chunk_ids else []) + [
        cid for cid in chunk_ids if cid != index
    ]
    panels = []
    for cid in ordered:
        if cid in prior.get("reuse", {}).get("chunks", ()):
            continue
        panel = [p for p in prior["passes"] if p["chunk"] == cid]
        if panel and len({p["provider"].partition(":")[0] for p in panel}) == len(
            panel
        ):
            panels.append(panel)
    return panels


def unchanged_panel(baseline, index, prompt, anchors):
    """Require entire files unchanged, even when a file spans several chunks."""
    panels = unchanged_panels(baseline, index, prompt, anchors)
    return panels[0] if panels else None
