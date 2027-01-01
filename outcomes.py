"""Local outcomes for exact reviewed revisions. Never a source of grades or routing."""

from collections import Counter, defaultdict, deque
from itertools import islice
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
import re
import tempfile
import time

import audits
import families
import judgments as j
import publish
import planner

FILE = "review-outcomes.json"
CODES = j.SIGNALS
DONE = ("clear", "findings", "posted")
DAY = 86400


def key(job, config):
    return hashlib.sha256(
        json.dumps([config["slugs"][job["repo"]], job["number"], job["head"]]).encode()
    ).hexdigest()


def load(root):
    path = root / FILE
    if path.is_symlink():
        raise ValueError("unexpected outcome symlink")
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    if data["version"] != 1 or not isinstance(data["rows"], dict):
        raise ValueError("unsupported outcome file")
    return data["rows"]


def update(root, changes):
    # Never hold this lock across a GitHub call. Agent and observer own distinct fields.
    with (root / "review-outcomes.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rows = load(root)
        for k, fields in changes.items():
            rows.setdefault(k, {}).update(fields)
        with tempfile.NamedTemporaryFile("w", dir=root, delete=False) as f:
            json.dump(dict(version=1, rows=rows), f)
        os.replace(f.name, root / FILE)


def signal(root, config, repo, number, head, code):
    if (
        repo not in config["slugs"]
        or not re.fullmatch(r"[a-zA-Z0-9_.-]+", repo)
        or not re.fullmatch("[1-9][0-9]{0,9}", number)
        or not j.SHA.fullmatch(head)
        or code not in CODES
    ):
        raise ValueError("expected registered repo, PR, full head and known signal")
    path = root / "jobs" / f"{repo}-{number}-{head}.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError("unknown review")
    job = json.loads(path.read_text())
    if (job["kind"], job["repo"], job["number"], job["head"]) != (
        "review",
        repo,
        int(number),
        head,
    ) or job["status"] not in DONE:
        raise ValueError("expected completed review")
    update(root, {key(job, config): {code: True}})
    return dict(recorded=code, grade=False)


def checks(rollup):
    if not rollup:
        return "unknown"
    connection = rollup["contexts"]
    if connection["pageInfo"]["hasNextPage"] is not False:
        return "unknown"
    states = set()
    for node in connection["nodes"]:
        if node["__typename"] == "CheckRun":
            if node["name"] == "CuttleCouncil receipt":
                continue
            states.add(node["conclusion"] or "PENDING")
        elif node["__typename"] == "StatusContext":
            states.add(node["state"])
        else:
            return "unknown"
    if states & {"FAILURE", "ERROR", "TIMED_OUT", "STARTUP_FAILURE", "ACTION_REQUIRED"}:
        return "failure"
    if "PENDING" in states:
        return "pending"
    if "SUCCESS" in states and states <= {"SUCCESS", "NEUTRAL", "SKIPPED"}:
        return "success"
    return "unknown"


def copilot(pr, head):
    """Match the GitHub bot by type and identity. Never ingest prose."""
    login = "copilot-pull-request-reviewer"

    def page(name):
        connection = pr[name]
        nodes = connection["nodes"]
        if connection["pageInfo"]["hasNextPage"] is not False or not isinstance(
            nodes, list
        ):
            raise ValueError("incomplete review history")
        return nodes

    def bot(actor):
        kind = actor["__typename"]
        if kind in ("Team", "Mannequin"):
            return False
        if kind not in ("Bot", "User") or not actor["login"]:
            raise ValueError("unknown reviewer")
        if actor["login"].lower() != login:
            return False
        if kind != "Bot":
            raise ValueError("ambiguous reviewer")
        return True

    try:
        pending = any(bot(row["requestedReviewer"]) for row in page("reviewRequests"))
        current = other = comments = tests = 0
        complete = True
        for row in page("reviews"):
            if not bot(row["author"]):
                continue
            if row["state"] == "PENDING":
                pending = True
                continue
            oid = row["commit"]["oid"]
            count = row["comments"]["totalCount"]
            if not j.SHA.fullmatch(oid) or type(count) is not int or count < 0:
                return None
            if row["state"] not in (
                "COMMENTED",
                "APPROVED",
                "CHANGES_REQUESTED",
                "DISMISSED",
            ):
                return None
            if oid != head:
                other += 1
            else:
                current += 1
                comments += count
                paths = row["comments"].get("nodes") or []
                if len(paths) != count:
                    complete = False
                else:
                    tests += sum(bool(planner.TEST.search(c["path"])) for c in paths)
        return dict(
            current=current,
            other=other,
            comments=comments,
            pending=pending,
            test_comments=tests if complete else None,
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def full_clear(job):
    return (
        job.get("status") == "clear"
        and job.get("complete") is True
        and not job.get("skipped")
        and not job.get("findings")
        and job.get("scope", {}).get("mode") == "full"
    )


def advice(job, pr, peer, ci):
    """Read-only triage. A candidate never grants authority to spend."""
    if peer is None or pr.get("headRefOid") != job["head"]:
        return "unknown"
    if peer["current"]:
        return "inspect_comments" if peer["comments"] else "reviewed"
    if peer["pending"]:
        return "pending"
    if peer["other"]:
        return "prior_review"
    if (
        pr.get("state") != "OPEN"
        or pr.get("isDraft") is not False
        or pr.get("reviewDecision") not in (None, "REVIEW_REQUIRED")
        or ci != "success"
        or not full_clear(job)
    ):
        return "skip"
    plan = job.get("plan", {})
    lines = plan.get("changed_lines", 0)
    code = plan.get("code_files", 0)
    tests = plan.get("test_files", 0)
    if code and "exception" in job.get("review_checks", []):
        return "candidate"
    if (code and lines >= 30 and plan.get("depth") == "high") or (
        tests >= 10 and lines >= 100 and code == 0
    ):
        return "candidate"
    return "skip"


def peer_check(root, config, job):
    """One fresh lookup for an agent. No side effects, even on ambiguous history."""
    result = dict(
        number=job["number"],
        head=job["head"],
        advisory="unknown",
        request_allowed=False,
        grade=False,
    )
    try:
        node = query([job], config)["r0"]
        pr = node["pullRequest"]
        observation = observe(node, config["slugs"][job["repo"]], job)
        peer = observation["copilot"]
        if observation["pr"] == "moved" or peer is None:
            return result
        suggestion = advice(job, pr, peer, observation["ci"])
        if suggestion == "candidate" and (
            pr.get("viewerDidAuthor") is not True
            or families.family(job) in families.held(root)
        ):
            suggestion = "skip"
        return dict(result, advisory=suggestion, copilot=peer, ci=observation["ci"])
    except (
        publish.r.Failure,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        return result


def observe(node, slug, job):
    if node["nameWithOwner"] != slug or node["object"]["oid"] != job["head"]:
        raise ValueError("unexpected revision")
    ci = checks(node["object"]["statusCheckRollup"])
    pr = node["pullRequest"]
    if pr["number"] != job["number"] or pr["headRepository"]["nameWithOwner"] != slug:
        raise ValueError("unexpected pull request")
    peer = copilot(pr, job["head"])
    if pr["headRefOid"] != job["head"]:
        return dict(ci=ci, pr="moved", decision=None, copilot=peer)
    state = pr["state"]
    decision = pr["reviewDecision"]
    if state not in ("OPEN", "CLOSED", "MERGED") or decision not in (
        None,
        "APPROVED",
        "CHANGES_REQUESTED",
        "REVIEW_REQUIRED",
    ):
        raise ValueError("unexpected pull request state")
    return dict(
        ci=ci, pr=state.lower(), decision=decision and decision.lower(), copilot=peer
    )


def query(batch, config):
    params = []
    fields = []
    variables = {}
    for i, job in enumerate(batch):
        owner, name = config["slugs"][job["repo"]].split("/")
        params.append(f"$o{i}:String!,$n{i}:String!,$p{i}:Int!,$h{i}:GitObjectID!")
        variables.update(
            {
                f"o{i}": owner,
                f"n{i}": name,
                f"p{i}": job["number"],
                f"h{i}": job["head"],
            }
        )
        fields.append(f"""r{i}:repository(owner:$o{i},name:$n{i}) {{
          nameWithOwner
          pullRequest(number:$p{i}) {{ number headRefOid headRepository {{ nameWithOwner }}
            state reviewDecision isDraft viewerDidAuthor
            reviews(first:50) {{ pageInfo {{ hasNextPage }} nodes {{
              author {{ __typename login }} state commit {{ oid }} comments(first:10) {{ totalCount nodes {{ path }} }}
            }} }}
            reviewRequests(first:50) {{ pageInfo {{ hasNextPage }} nodes {{
              requestedReviewer {{ __typename ... on Bot {{ login }} ... on User {{ login }} }}
            }} }}
          }}
          object(oid:$h{i}) {{ ... on Commit {{ oid statusCheckRollup {{
            contexts(first:100) {{ pageInfo {{ hasNextPage }} nodes {{
              __typename ... on CheckRun {{name conclusion}} ... on StatusContext {{state}}
            }} }}
          }} }} }}
        }}""")
    return publish._graphql(
        "query(" + ",".join(params) + "){" + " ".join(fields) + "}", variables, 5
    )


def collect(root, config, *, now=None):
    """Called under the supervisor lock only on idle polls. One bounded request."""
    if not config.get("post_findings"):
        return
    now = int(time.time()) if now is None else now
    rows = load(root)
    if any(row.get("attempt", 0) > now - 60 for row in rows.values()):
        return
    # Use the filename index to avoid loading the entire review archive on every poll.
    due = []
    for path in (root / "jobs").glob("*.json"):
        parts = path.stem.rsplit("-", 2)
        if len(parts) != 3:
            continue
        repo, num, head = parts
        if (
            repo not in config["slugs"]
            or not re.fullmatch("[1-9][0-9]{0,9}", num)
            or not j.SHA.fullmatch(head)
        ):
            continue
        ref = dict(repo=repo, number=int(num), head=head)
        row = rows.get(key(ref, config), {})
        if row.get("next", 0) > now or path.is_symlink():
            continue
        stamp = path.stat().st_mtime
        if stamp >= now - 7 * DAY:
            due.append((-stamp, path, ref))
    batch = []
    # Rotate the bounded scan past ineligible or malformed records.
    due.sort()
    if len(due) > 128:
        start = 64 * ((now // 60) % ((len(due) + 63) // 64))
        due = due[:64] + due[start : start + 64] if start else due[:128]
    for _, path, ref in due:
        try:
            job = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if (
            job.get("kind") == "review"
            and job.get("status") in DONE
            and all(job.get(k) == v for k, v in ref.items())
            and now - 7 * DAY <= job["updated"] <= now
        ):
            batch.append(job)
            if len(batch) == 6:
                break
    if not batch:
        return
    try:
        data = query(batch, config)
    except (
        publish.r.Failure,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        data = {}
    changes = {}
    for i, job in enumerate(batch):
        fields = dict(attempt=now)
        try:
            fields.update(observe(data[f"r{i}"], config["slugs"][job["repo"]], job))
            fields.update(observed=now, unavailable=False)
            if fields["ci"] in ("pending", "unknown"):
                delay = 600 if now - job["updated"] < 3600 else 6 * 3600
            elif fields["pr"] == "open":
                delay = 3600
            else:
                delay = DAY
        except (KeyError, TypeError, ValueError):
            fields.update(unavailable=True, ci="unknown", pr="unknown", decision=None)
            delay = 1800
        fields["next"] = now + delay
        changes[key(job, config)] = fields
    update(root, changes)
    return len(batch)


def metrics(job, row, decisions):
    c = Counter(reviews=1)
    plan = job.get("plan", {})
    scope = job.get("scope", {})
    if plan.get("ci", {}).get("pending"):
        c["ci_pending_at_review"] += 1
    if row.get("unavailable"):
        c["lookup_unavailable"] += 1
    c["ci_" + row.get("ci", "unknown")] += 1
    c["pr_" + row.get("pr", "unknown")] += 1
    if row.get("decision"):
        c["decision_" + row["decision"]] += 1
    peer = row.get("copilot")
    if peer is not None and not row.get("unavailable"):
        c["copilot_observed_heads"] += 1
        if peer["current"]:
            c["copilot_matched_heads"] += 1
            c["copilot_submissions"] += peer["current"]
            c["copilot_inline_comments"] += peer["comments"]
            if peer["test_comments"] is not None:
                c["copilot_classified_comments"] += peer["comments"]
                c["copilot_test_comments"] += peer["test_comments"]
            if full_clear(job):
                c["copilot_full_clear_heads"] += 1
                if peer["comments"]:
                    c["copilot_comments_on_clear_heads"] += 1
    signals = {code for code in CODES if row.get(code)}
    refresh = job.get("ci_refresh", {}).get("result")
    if refresh in ("passed", "pending", "failed", "unavailable", "coverage_changed"):
        c["ci_refresh_" + refresh] += 1
        if refresh == "passed" and (
            scope.get("mode") == "incremental" or job.get("reuse")
        ):
            c["focused_after_refresh"] += 1
    c["complete" if job.get("complete") else "partial"] += 1
    if scope.get("mode") == "incremental":
        c["incremental"] += 1
        if scope.get("strategy") in ("small_docs", "add_tests"):
            c[scope["strategy"]] += 1
        c["bytes_omitted"] += scope["full_bytes"] - scope["selected_bytes"]
    if "reviewer" in job.get("calls", {}):
        c["metered_reviews"] += 1
        c["reviewer_calls"] += job["calls"]["reviewer"]
    if "review" in job.get("seconds", {}):
        c["timed_reviews"] += 1
        c["review_seconds"] += job["seconds"]["review"]
    for ident, kind, _, _, _ in j.identities([job]):
        label = j.outcome(decisions, ident, job["head"])
        c[kind + "_" + label] += 1
        if (
            kind == "finding"
            and label == "confirmed"
            and decisions[ident]["source"] == "verified_repro"
        ):
            c["verified_fixes"] += 1
            submitted = decisions[ident].get("repair_signals")
            if isinstance(submitted, list):
                c["agent_repaired"] = 1
                signals.update(CODES.intersection(submitted))
    for code in signals:
        c["agent_" + code] = 1
    if c["verified_fixes"]:
        c["heads_with_fix"] += 1
    return c


def forecast(samples, now):
    """Predict recorded proof within a day, never defect probability.

    Replay in time order, delaying training until the entire outcome window
    closes. Weight each PR equally within a bucket. Exclude the same PR
    from both estimates. Shrink sparse groups towards the repository rate.
    """
    pools = defaultdict(dict)
    waiting = deque()
    scores = defaultdict(Counter)

    def mass(pool, exclude=None):
        return sum(yes / count for pr, (yes, count) in pool.items() if pr != exclude)

    def mature(at):
        while waiting and waiting[0][0] + DAY <= at:
            _, repo, family, bucket, hit = waiting.popleft()
            for group in ("all", bucket):
                pool = pools[repo, group]
                yes, count = pool.pop(family, (0, 0))
                pool[family] = (yes + hit, count + 1)
                if len(pool) > 100:
                    del pool[next(iter(pool))]

    for stamp, repo, family, bucket, hit in samples:
        if stamp + DAY > now:
            break
        mature(stamp)
        waiting.append((stamp, repo, family, bucket, hit))
        base = pools[repo, "all"]
        cohort = pools[repo, bucket]
        n = len(base) - (family in base)
        m = len(cohort) - (family in cohort)
        if n < 20 or m < 5:
            continue
        rate = (mass(base, family) + 1) / (n + 2)
        adapted = (mass(cohort, family) + 10 * rate) / (m + 10)
        day = datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()
        for period in ("overall", day):
            score = scores[period]
            score["samples"] += 1
            score["observed"] += hit
            score["baseline"] += (rate - hit) ** 2
            score["adaptive"] += (adapted - hit) ** 2
    mature(now)
    for score in scores.values():
        for model in ("baseline", "adaptive"):
            score[model] = round(score[model] / score["samples"], 6)
    estimates = []
    for (repo, bucket), pool in sorted(pools.items()):
        if bucket == "all" or not pool:
            continue
        base = pools[repo, "all"]
        rate = (mass(base) + 1) / (len(base) + 2)
        predicted = (mass(pool) + 10 * rate) / (len(pool) + 10)
        estimates.append(
            dict(
                repo=repo,
                bucket=bucket,
                families=len(pool),
                proof_rate=round(predicted, 4),
                repo_rate=round(rate, 4),
            )
        )
    return dict(
        target="verified_finding_recorded_24h", brier=scores, estimates=estimates
    )


def _severity_votes(job):
    """One rating per verified attempt and unambiguous evidence anchor."""
    if not (
        job.get("complete") is True
        and not job.get("skipped")
        and job.get("review_version")
        and j.SHA.fullmatch(job.get("head") or "")
    ):
        return
    claims = {
        obs: defect["id"]
        for defect in job.get("defects", [])
        if defect.get("reason") in ("distinct", "equivalent")
        if j.HEX.fullmatch(defect.get("id") or "")
        for obs in defect["observations"]
    }
    # Never conflate distinct paths sharing a remedy with paraphrases.
    overlaps = {}
    findings = job.get("findings", [])
    if findings and len(findings) == len(job.get("defects", [])):
        ids = {
            id(item): d["observations"][0]
            for item, d in zip(findings, job["defects"])
            if len(d["observations"]) == 1
        }
        neighbors = publish.neighbors_for(job)
        for item_id, peers in neighbors.items():
            if len(peers) == 1:
                peer, label = peers[0]
                if label == "Possible overlap" and len(neighbors[id(peer)]) == 1:
                    overlaps[ids[item_id]] = ids[id(peer)]
    for run in job.get("passes", []):
        if (
            run.get("verified") is not True
            or run.get("cached") is not False
            or not run.get("role")
            or not j.HEX.fullmatch(run.get("id") or "")
            or not j.HEX.fullmatch(run.get("context") or "")
        ):
            continue
        ratings = run.get("observations", [])
        counts = Counter(obs.get("evidence") for obs in ratings)
        for obs in ratings:
            evidence = obs.get("evidence")
            if (
                counts[evidence] != 1
                or not j.HEX.fullmatch(evidence or "")
                or not j.HEX.fullmatch(obs.get("id") or "")
                or obs.get("severity") not in ("P0", "P1", "P2", "P3")
            ):
                continue
            yield dict(
                anchor=audits.fingerprint(
                    [job["head"], job["review_version"], run["context"], evidence]
                ),
                attempt=run["id"],
                role=audits.fingerprint(run["role"]),
                observation=obs["id"],
                claim=claims.get(obs["id"]),
                overlap=overlaps.get(obs["id"]),
                severity=obs["severity"],
            )


def severity_benchmark(root, config, jobs, *, remember=False):
    """Compare ratings within a panel and across repeats of the same input.

    The idle collector retains opaque votes across job replacement. Replaying
    a saved panel never adds another independent vote. Each anchor contributes
    at most once to each denominator, regardless of how often it was replayed.
    """
    path = root / "severity-panels.json"
    if path.is_symlink():
        raise ValueError("unexpected severity panel symlink")
    held = families.held(root)
    repos = {audits.fingerprint([k, v]) for k, v in config["slugs"].items()}
    panels = {}
    if path.exists():
        for panel in json.loads(path.read_text()):
            if panel["repo"] in repos and panel["family"] not in held:
                panels[panel["id"]] = panel
    for job in jobs:
        if (
            job.get("kind") != "review"
            or job.get("status") not in DONE
            or job["repo"] not in config["slugs"]
            or families.family(job) in held
        ):
            continue
        votes = list(_severity_votes(job))
        if votes:
            repo = job["repo"]
            ident = audits.fingerprint(
                [families.family(job), job["head"], sorted({v["attempt"] for v in votes})]
            )
            panels[ident] = dict(
                id=ident,
                family=families.family(job),
                repo=audits.fingerprint([repo, config["slugs"][repo]]),
                updated=job["updated"],
                votes=votes,
            )
    if remember:
        recent = sorted(panels.values(), key=lambda p: p["updated"])[-2500:]
        with tempfile.NamedTemporaryFile("w", dir=root, delete=False) as f:
            json.dump(recent, f)
        os.replace(f.name, path)

    anchors = defaultdict(dict)
    for panel in panels.values():
        for vote in panel["votes"]:
            key = panel["repo"], panel["family"], vote["anchor"]
            anchors[key].setdefault(vote["attempt"], (panel["id"], vote))
    result = dict(
        mode="shadow",
        cases=[],
        reviewer=dict(compared=0, disagreed=0),
        repeat=dict(compared=0, disagreed=0),
    )
    for key, attempts in sorted(anchors.items()):
        if len(attempts) < 2:
            continue
        by_panel = defaultdict(list)
        for panel, vote in attempts.values():
            by_panel[panel].append(vote)
        flags = []
        independent = [
            votes for votes in by_panel.values() if len({v["role"] for v in votes}) > 1
        ]
        if independent:
            result["reviewer"]["compared"] += 1
            if any(len({v["severity"] for v in votes}) > 1 for votes in independent):
                flags.append("reviewer")
        by_role = defaultdict(dict)
        for panel, vote in attempts.values():
            by_role[vote["role"]][panel] = vote["severity"]
        repeats = [ratings for ratings in by_role.values() if len(ratings) > 1]
        if repeats:
            result["repeat"]["compared"] += 1
            if any(len(set(ratings.values())) > 1 for ratings in repeats):
                flags.append("repeat")
        if flags:
            for flag in flags:
                result[flag]["disagreed"] += 1
            claims = {v["claim"] for _, v in attempts.values()}
            match = "anchor_only"
            if len(claims) == 1 and None not in claims:
                match = "equivalent"
            elif (
                len(attempts) == 2
                and len(by_panel) == 1
                and {v["overlap"] for _, v in attempts.values()}
                == {v["observation"] for _, v in attempts.values()}
            ):
                match = "possible_overlap"
            result["cases"].append(
                dict(
                    id=audits.fingerprint(key),
                    match=match,
                    sources=flags,
                    ratings=sorted(
                        (v["observation"], v["severity"]) for _, v in attempts.values()
                    ),
                )
            )
    return result


def refresh(root, config):
    """Rebuild a private shadow snapshot at most hourly, outside the delivery path."""
    path = root / "feedback-trends.json"
    if path.exists() and time.time() - path.stat().st_mtime < 3600:
        return
    # Limit the scheduled fit. The explicit report can replay the whole archive.
    summary = report(root, config, limit=2500, remember=True)
    with tempfile.NamedTemporaryFile("w", dir=root, delete=False) as f:
        json.dump(summary, f)
    os.replace(f.name, path)


def report(root, config, limit=None, *, remember=False):
    """Join on demand so corrected evidence, new holdouts and replays stay accurate."""
    rows = load(root)
    held = families.held(root)
    events = j.history(root)
    decisions = j.latest(events)
    reviewer = {
        (e["id"], e["review_head"]): e["review_reason"]
        for e in events
        if e["source"] == "suggestion" and e.get("review_reason") in j.REVIEW_REASONS
    }
    total = Counter()
    daily = defaultdict(Counter)
    groups = defaultdict(Counter)
    seen = Counter()
    samples = []
    protected = 0
    jobs = sorted(
        (
            x
            for x in islice(j.records(root), limit)
            if x.get("kind") == "review"
            and x.get("status") in DONE
            and x["repo"] in config["slugs"]
        ),
        key=lambda x: x["updated"],
    )
    severity = severity_benchmark(root, config, jobs, remember=remember)
    cases = severity.pop("cases")
    severity["unstable"] = len(cases)
    severity["matches"] = Counter(c["match"] for c in cases)
    for job in jobs:
        family = families.family(job)
        if family in held:
            protected += 1
            continue
        repo = job["repo"]
        day = datetime.fromtimestamp(job["updated"], timezone.utc).date().isoformat()
        c = metrics(job, rows.get(key(job, config), {}), decisions)
        for ident, kind_id, _, run, _ in j.identities([job]):
            if kind_id != "finding" or run.get("verified") is not True:
                continue
            c["reviewer_eligible"] += 1
            if reason := reviewer.get((ident, job["head"])):
                c["reviewer_feedback"] += 1
                c["reviewer_" + reason] += 1
                if ident in decisions:
                    c["reviewer_later_graded"] += 1
        plan = job.get("plan", {})
        kind = (
            "code"
            if plan.get("code_files")
            else "tests" if plan.get("test_files") else "docs" if plan else "unknown"
        )
        lines = job.get("scope", {}).get(
            "delta_lines", job.get("replan_shadow", {}).get("delta_lines")
        )
        stage = (
            "first"
            if family not in seen
            else (
                "repeat_unknown"
                if lines is None
                else "repeat_small" if lines < 80 else "repeat_large"
            )
        )
        seen[family] += 1
        size = "small" if plan.get("changed_lines", 0) < 80 else "large"
        round_no = min(3, seen[family])
        bucket = f"{kind}_{size}_round{round_no}"
        c["round_" + str(round_no)] += 1
        if (
            job.get("complete")
            and plan
            and not any(p.get("cached") for p in job.get("passes", []))
            and job.get("passes")
        ):
            hit = any(
                kind_id == "finding"
                and j.outcome(decisions, ident, job["head"]) == "confirmed"
                and decisions[ident]["source"] == "verified_repro"
                and job["updated"]
                <= decisions[ident].get("time", 0)
                < job["updated"] + DAY
                for ident, kind_id, *_ in j.identities([job])
            )
            samples.append((job["updated"], repo, family, bucket, hit))
        c[stage] += 1
        c[kind] += 1
        total.update(c)
        daily[day].update(c)
        groups[(repo, kind, stage)].update(c)
    return dict(
        mode="shadow",
        as_of=int(time.time()),
        archive_limit=limit,
        severity=severity,
        forecast=forecast(samples, int(time.time())),
        protected=protected,
        total=total,
        daily=daily,
        cohorts=[
            dict(repo=repo, kind=kind, stage=stage, counts=c)
            for (repo, kind, stage), c in sorted(groups.items())
        ],
    )
