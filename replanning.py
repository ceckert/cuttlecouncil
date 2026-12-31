"""Local counterfactual plans. Never select reviewers, publish or populate caches."""

from collections import Counter
import hashlib
import json
import os
from pathlib import PurePosixPath
import re
import tempfile

import context_index
import evaluation
import families
import followup
import judgments
import planner
import publish
import review as r
import system_one


def repair_prompt(lines, dispute):
    """Only supplied added lines. Do not repeat the first reviewer's claims."""
    targets = dispute.locations
    if not 1 <= len(targets) <= 5 or not targets <= lines.keys():
        raise r.Failure("unsupported citation set")
    rows = []
    for path, n in sorted(targets):
        rows.append("Check " + json.dumps([path, n]) + "\n")
        for i in range(n - 2, n + 3):
            if (path, i) in lines:
                rows.append(f"+{i}:" + lines[path, i] + "\n")
    prompt = (
        r.PROMPT + "Independently assess only the listed [path, line] targets. "
        "Nearby added lines are context only. Omitted lines are unknown. "
        "Abstain where the supplied text is insufficient.\n" + "".join(rows)
    )
    if len(prompt.encode()) > 8192:
        raise r.Failure("citation window too large")
    return prompt


def check_repair(lines, dispute, findings):
    """Validate every quote and restrict the independent answer to the target set."""
    publish.verify_evidence(findings, lines)
    checked = publish.validate(findings, dispute.locations, unique=False)
    dispute.check_replacement(checked)
    return checked


def prepare_repair(timing, prompt, lines, dispute, cwd):
    """Use the scanned original if the window would be too large to build."""
    try:
        candidate = repair_prompt(lines, dispute)
    except r.Failure:
        if timing is not None:
            timing["citation_repair"] = dict(unavailable=True)
        return prompt
    r.scan(candidate, cwd)
    if timing is not None:
        timing["citation_repair"] = dict(
            targets=len(dispute.locations),
            original_bytes=len(prompt.encode()),
            focused_bytes=len(candidate.encode()),
        )
    return candidate


def local_git(*args, cwd):
    return r.run(
        ["git", *args], cwd=cwd, timeout=1, env=dict(os.environ, GIT_NO_LAZY_FETCH="1")
    )[0]


def low_risk(plan):
    scores = plan["classifier"]
    limits = system_one.DEFAULT_THRESHOLDS
    return (
        scores["backend"] == "jev"
        and plan["depth"] in ("low", "medium")
        and 0 <= scores["blast_radius"] < limits["high_blast"]
        and 0 <= scores["domain_risk"] < limits["high_domain"]
        and 0 <= scores["test_gap_risk"] < limits["regression"]
        and 0 <= scores["concurrency_failure_risk"] < limits["resilience"]
    )


def propose(config, job, prior, parts, paths, verify, delta_anchors=None):
    """Combine the existing Jev assessment with structural signals since last head."""
    result = dict(chunks=[], reason="no_baseline")
    if not prior:
        return result
    if any(
        not re.fullmatch("[0-9a-f]{40}", j[k])
        for j in (prior, job)
        for k in ("merge_base", "head", "base")
    ):
        return dict(result, reason="invalid_revision")
    if any(job[k] != prior[k] for k in ("repo", "number", "merge_base")):
        return dict(result, reason="different_history")
    directory = config["repos"][job["repo"]]
    old, new = prior["head"], job["head"]
    local_git("merge-base", "--is-ancestor", old, new, cwd=directory)
    stats, patch = planner.read_patch(old, new, repo=directory, git=local_git)
    if delta_anchors is not None:
        names = [row.split("\t", 2)[2] for row in stats.rstrip("\0").split("\0") if row]
        try:
            files = context_index.changes(names, patch.encode())
            delta_anchors.update((p, n) for p, data in files.items() for n in data["added"])
        except (ValueError, r.Failure):
            pass
    ci = job["plan"]["ci"]
    delta = planner.assess(stats, patch, ci)
    # Dry-run the same allowlisted Jev input pipeline as a full PR. No second
    # API request. Only the two actual whole-PR predictions supply model scores.
    state = system_one.build_payload(
        planner.jev_features(delta, stats=stats, diff=patch)
    )["state"]
    result.update(
        delta_files=state["files"],
        delta_lines=state["changed_lines"],
        delta_depth=delta["depth"],
    )
    if (
        not state["files"]
        or delta["depth"] == "high"
        or state["risks"]
        or state["assertions_removed"]
        or state["skipped_tests_added"]
        or state["error_branches_changed"]
        or state["is_dependency_bump"]
        or any(
            planner.DEP_FILE_RE.search(row.split("\t", 2)[2])
            for row in stats.rstrip("\0").split("\0")
            if row
        )
        or any(v for k, v in state.items() if k.startswith("touches_"))
        or re.search(
            r"^(?:deleted file|old mode|new mode|Binary files |[-+]Subproject commit )",
            patch,
            re.M,
        )
    ):
        return dict(result, reason="delta_risk")
    if not all(low_risk(j["plan"]) for j in (job, prior)) or any(
        j["plan"]["ci"]["patch_percent"] is not None
        and j["plan"]["ci"]["patch_percent"] < 80
        for j in (job, prior)
    ):
        return dict(result, reason="jev_risk")
    if any(
        j["plan"]["ci"]["pending"]
        or j["plan"]["ci"]["failed"]
        or not j["plan"]["ci"]["checks"]
        for j in (job, prior)
    ):
        return dict(result, reason="ci")
    if (
        not config.get("incremental")
        or prior.get("reuse")
        or any(run.get("cached") for run in prior["passes"])
        or job["chunks"] < 2
        or not followup.compatible_panel(config, job, prior)
        or any(j["context"]["status"] != "indexed" for j in (prior, job))
        or any(prior["plan"][k] != job["plan"][k] for k in ("depth", "seats"))
        or prior["plan"]["classifier"]["model"] != job["plan"]["classifier"]["model"]
    ):
        return dict(result, reason="incompatible")
    changed = {row.split("\t", 2)[2] for row in stats.rstrip("\0").split("\0")}
    revisit = changed | followup.finding_paths(prior)
    replay = parts is None
    if replay:
        parts, paths = reconstruct(job, directory)
    if not revisit < set(paths) or len(parts) != job["chunks"]:
        return dict(result, reason="no_subset")
    # A changed sibling may affect a whole package. Also require identical
    # fragment text including hints, verified against the original head's cache.
    parents = {PurePosixPath(p).parent for p in revisit}
    exclude = {p for p in paths if PurePosixPath(p).parent in parents}
    slug = config["slugs"][job["repo"]]
    seen = set()
    for i, (prompt, lines) in enumerate(parts, 1):
        context = hashlib.sha256((slug + "\0" + prompt).encode()).hexdigest()
        if replay and [
            run["context"] for run in job["passes"] if run["chunk"] == i
        ] != [context for _ in job["plan"]["seats"]]:
            continue
        for panel in followup.unchanged_panels((prior, exclude), i, prompt, lines):
            if panel[0]["chunk"] in seen or any(p["context"] != context for p in panel):
                continue
            if verify(
                prior,
                panel,
                slug,
                followup.chunk_plan(prior["plan"]),
                prompt,
                i,
                context,
            ):
                result["chunks"].append(i)
                seen.add(panel[0]["chunk"])
                break
    return dict(result, reason="selective" if result["chunks"] else "no_verified_panel")


def reconstruct(job, directory):
    """Only for offline replay. Verify reconstructed inputs against saved digests."""
    paths = []

    def select(names, raw):
        if b"Subproject commit " in raw:
            raise r.Failure("unsupported gitlink")
        paths.extend(names)
        return raw

    topics = job["focus"]
    focus = "Pay particular attention to " + ", ".join(topics) + ".\n" if topics else ""
    with tempfile.TemporaryDirectory() as cwd:
        parts = r.prepare(
            job["merge_base"], job["head"], cwd, focus, repo=directory, select=select
        )
    return parts, paths


def specialist(job, prior, proposal, focused):
    """Shadow only. Test deferring one marginal role on a small quiet repeat."""
    if (
        not prior
        or proposal.get("reason")
        not in (
            "jev_risk",
            "incompatible",
            "no_subset",
            "no_verified_panel",
            "selective",
        )
        or proposal["delta_files"] > 4
        or proposal["delta_lines"] > 80
        or focused
        or prior.get("status") != "clear"
        or prior.get("findings") != []
        or prior.get("complete") is not True
        or prior.get("skipped")
        or prior.get("reuse")
        or any(prior[k] != job[k] for k in ("base", "policy", "focus"))
    ):
        return None
    plan = job["plan"]
    roles = [s["role"] for s in plan["seats"]]
    if len(roles) < 2 or roles[0] != "correctness":
        return None
    for item in (prior, job):
        p = item["plan"]
        ci, scores = p["ci"], p["classifier"]
        coverage = item["context"]["coverage"]
        if (
            item["scope"]["mode"] != "full"
            or p["assertions_removed"]
            or not ci["checks"]
            or ci["pending"]
            or ci["failed"]
            or (ci["patch_percent"] is not None and ci["patch_percent"] < 80)
            or coverage["covered"] < coverage["total"]
            or set(p["reasons"]).intersection(planner.RISKS)
            or scores["backend"] != "jev"
            or scores["model"] != plan["classifier"]["model"]
            or p["depth"] not in ("low", "medium")
            or not 0 <= scores["domain_risk"] < 1.2
            or not 0 <= scores["blast_radius"] < 1.4
            or not 0 <= scores["test_gap_risk"] < 0.70
            or not 0 <= scores["concurrency_failure_risk"] < 0.70
            or [s["role"] for s in p["seats"]] != roles
            or item["chunks"] != 1
        ):
            return None
    if [r["role"] for r in prior["passes"]] != roles or any(
        r["verified"] is not True or r["cached"] is not False or r["observations"]
        for r in prior["passes"]
    ):
        return None
    # Retain correctness and the stronger specialist if both were requested.
    return min(roles[1:], key=lambda role: plan["classifier"]["needs_" + role])


def freeze(job, prior, probes):
    job.pop("specialist_trial", None)
    if prior and job["scope"].get("mode") == "full":
        try:
            proposal = job["replan_shadow"]
            role = specialist(job, prior, proposal, probes)
            job["specialist_trial"] = dict(version=1, omit=role)
        except (ValueError, TypeError, AttributeError, KeyError):
            pass


def observe(root, config, job, parts, prepared, verify, delta_anchors=None):
    try:
        if job["plan"].get("classifier", {}).get("backend") != "jev":
            return
        paths, raw = prepared
        if b"Subproject commit " in raw:
            return
        prior = followup.previous(root, job)
        proposal = propose(config, job, prior, parts, paths, verify, delta_anchors)
        if prior:
            proposal["baseline"] = prior["head"]
        job["replan_shadow"] = proposal
        return prior
    except Exception:
        job["replan_shadow"] = dict(reason="unavailable", chunks=[])


def comparison():
    return dict(
        passes=0, model_seconds=0, observations=0, confirmed=0, pass_grades=Counter()
    )


def score(group, run, job, decisions):
    group["passes"] += 1
    if evaluation.duration(run.get("seconds")):
        group["model_seconds"] += run["seconds"]
    group["pass_grades"][judgments.outcome(decisions, run["id"], job["head"])] += 1
    for observation in run["observations"]:
        group["observations"] += 1
        if judgments.outcome(decisions, observation["id"], job["head"]) == "confirmed":
            group["confirmed"] += 1


def report(root, config, limit, verify):
    """Replay locally in time order. Exclude the protected family sample."""
    held = families.held(root)
    decisions = judgments.latest(judgments.history(root))
    rows = sorted(
        (
            j
            for j in judgments.records(root)
            if j.get("kind") == "review"
            and families.family(j) not in held
            and not followup.unstarted(j)
        ),
        key=lambda j: j["updated"],
    )

    def reviewed(j):
        return (
            j.get("calls", {}).get("reviewer", 0) > 0
            and j.get("plan", {}).get("classifier", {}).get("backend") == "jev"
        )

    sample = [j for j in rows if reviewed(j)][-limit:]
    selected = {id(j) for j in sample}
    previous = {}
    times = Counter((families.family(j), j["updated"]) for j in rows)
    reasons = Counter()
    by_depth = Counter()
    projected = comparison()
    identical = comparison()
    repairs = Counter(
        retries=0, measured=0, focused_attempts=0, focused_verified=0, partial_reports=0
    )
    repeats = small = small_calls = recorded = 0
    for job in rows:
        key = families.family(job)
        prior = previous.get(key)
        previous[key] = job
        if id(job) not in selected:
            continue
        if job.get("evidence_retry"):
            repairs["retries"] += 1
            info = job.get("citation_repair", job.get("repair_shadow", {}))
            if "citation_repair" in job:
                if info.get("attempted"):
                    repairs["focused_attempts"] += 1
                    if job["evidence_retry"] == "verified":
                        repairs["focused_verified"] += 1
                if (
                    any(
                        item.get("reason") == "unconfirmed citations"
                        for item in job.get("skipped", [])
                    )
                    and job["status"] in evaluation.DELIVERED
                ):
                    repairs["partial_reports"] += 1
            if "focused_bytes" in info:
                repairs["measured"] += 1
                if "compatible" in info:
                    repairs["answers_checked"] += 1
                    repairs["compatible_answers"] += int(info["compatible"])
                for k in ("original_bytes", "focused_bytes", "targets"):
                    repairs[k] += info[k]
        if not prior:
            continue
        repeats += 1
        if any(times[key, j["updated"]] != 1 for j in (job, prior)):
            reasons["ambiguous_order"] += 1
            continue
        try:
            if "replan_shadow" in job:
                plan = job["replan_shadow"]
                if plan.get("baseline") != prior["head"]:
                    reasons["baseline_changed"] += 1
                    continue
                recorded += 1
            else:
                plan = propose(config, job, prior, None, None, verify)
        except (r.Failure, OSError, ValueError, KeyError, TypeError, AttributeError):
            plan = dict(reason="unavailable", chunks=[])
        reasons[plan["reason"]] += 1
        if "delta_files" in plan:
            by_depth[plan["delta_depth"]] += 1
            if 0 < plan["delta_files"] * 4 <= job["plan"]["files"] and prior.get(
                "complete"
            ):
                small += 1
                small_calls += job["calls"]["reviewer"]
        if not job.get("complete") or job.get("scope", {}).get("mode") != "full":
            continue
        # A deliberately naive comparator, never a decision rule. Count a
        # prior clean pass once, even when several chunks share a context.
        clean = Counter(
            (run["context"], run["role"])
            for _, run in evaluation.attempts([prior])
            if prior.get("complete")
            and run.get("verified")
            and run.get("context")
            and run.get("observations") == []
        )
        for _, run in evaluation.attempts([job]):
            if not run.get("verified"):
                continue
            match = (run.get("context"), run["role"])
            if clean[match]:
                clean[match] -= 1
                score(identical, run, job, decisions)
            if run["chunk"] in plan["chunks"]:
                score(projected, run, job, decisions)
    done = [
        j for j in sample if j.get("complete") and j["status"] in evaluation.DELIVERED
    ]
    return dict(
        mode="shadow",
        reviews=len(sample),
        complete=len(done),
        reviewer_calls=sum(j["calls"]["reviewer"] for j in sample),
        completion_seconds=evaluation.timing_summary(done).get("total"),
        repeats=repeats,
        recorded=recorded,
        decisions=reasons,
        local_delta_depth=by_depth,
        small_deltas=small,
        calls_on_small_deltas=small_calls,
        would_skip=projected,
        same_fragment_and_role=identical,
        citation_repair=repairs,
    )
