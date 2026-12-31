"""Prospective, owner-adjudicated PR family controls. Never used for routing."""

import fcntl
from itertools import islice
import json
import secrets
import time

import audits
import evaluation as ev
import judgments as j

FILE = "family-audits.json"
MIN_FAMILIES = 60


def family(job):
    return audits.fingerprint([job["repo"], job["number"]])


def lane(salt, key):
    bucket = int(audits.fingerprint([salt, key]), 16) % 10
    return "holdout" if bucket < 3 else "discovery" if bucket < 6 else "skip"


def load(root):
    path = root / FILE
    if path.is_symlink():
        raise ValueError("unexpected family ledger symlink")
    if not path.exists():
        return dict(version=1, salt=secrets.token_hex(32), seen={}, items={}, since=0)
    state = json.loads(path.read_text())
    if (
        state["version"] != 1
        or not j.HEX.fullmatch(state["salt"])
        or not isinstance(state["seen"], dict)
        or not isinstance(state["items"], dict)
        or type(state["since"]) is not int
    ):
        raise ValueError("invalid family ledger")
    if len({v["family"] for v in state["items"].values()}) != len(state["items"]):
        raise ValueError("duplicate family")
    selected = {k for k, v in state["seen"].items() if v in ("holdout", "discovery")}
    if selected != {v["family"] for v in state["items"].values()}:
        raise ValueError("missing family member")
    for key, row in state["items"].items():
        if (
            not j.HEX.fullmatch(key)
            or state["seen"].get(row["family"]) != row["lane"]
            or row["lane"] not in ("discovery", "holdout")
            or not j.SHA.fullmatch(row["head"])
            or not j.HEX.fullmatch(row["binding"])
            or (
                "truth" in row
                and (
                    row["truth"] not in ("positive", "clean")
                    or not row["proof"]
                    or len(set(row["proof"])) != len(row["proof"])
                    or not all(j.HEX.fullmatch(t) for t in row["proof"])
                )
            )
            or (
                "match" in row
                and ("truth" not in row or set(row["match"]) != {"pass", "report"})
            )
        ):
            raise ValueError("invalid family member")
    return state


def held(root):
    return {k for k, v in load(root)["seen"].items() if v == "holdout"}


def binding(job, run):
    return audits.fingerprint(
        [
            audits.report_id(job),
            run,
            job.get("scope"),
            job.get("merge_base"),
            job.get("chunks"),
            job.get("review_version"),
        ]
    )


def collect(root):
    """One independent draw per new family, even during specialist sampling."""
    with (root / "family-audits.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = load(root)
        now = time.time_ns()
        settings = root / "settings.json"
        slugs = json.loads(settings.read_text())["slugs"] if settings.exists() else None
        since = (
            state["since"] if state.get("registry") == audits.fingerprint(slugs) else 0
        )
        changed = []
        for path in (root / "jobs").glob("*.json"):
            if path.stat().st_mtime_ns < since or path.is_symlink():
                continue
            job = json.loads(path.read_text())
            if job.get("status") not in ev.DELIVERED or (
                slugs is not None and job.get("repo") not in slugs
            ):
                continue
            # Earlier revisions could already have informed prompt development.
            if "defects" not in job:
                state["seen"].setdefault(family(job), "historical")
            else:
                changed.append(job)
        for job in sorted(changed, key=lambda x: (x.get("updated", 0), x["head"])):
            group = family(job)
            if group in state["seen"] or not audits.report_id(job):
                continue
            pool = [
                (key, run)
                for key, kind, _, run in audits.eligible([job])
                if kind == "audit"
                and run.get("verified") is True
                and run.get("cached") is False
                and j.HEX.fullmatch(run.get("digest") or "")
                and j.HEX.fullmatch(run.get("context") or "")
            ]
            if not pool:
                continue
            cohort = lane(state["salt"], group)
            state["seen"][group] = cohort
            if cohort != "skip":
                key, run = secrets.choice(pool)
                if key in state["items"]:
                    raise ValueError("reused pass identity")
                state["items"][key] = dict(
                    family=group,
                    head=job["head"],
                    lane=cohort,
                    binding=binding(job, run),
                )
        # Overlap atomic renames around the poll boundary. Family IDs are idempotent.
        state.update(since=now - 2_000_000_000, registry=audits.fingerprint(slugs))
        audits.store(root, state, FILE)


def backtest(root):
    """Track later fixes by original observation, never infer correctness from silence."""
    latest = j.latest(j.history(root))
    verified = represented = legacy = collisions = 0
    seen = set()
    for key, kind, job, run, obs in j.identities(audits.records(root)):
        if (
            key in seen
            or kind != "finding"
            or latest.get(key, {}).get("source") != "verified_repro"
            or j.outcome(latest, key, job["head"]) != "confirmed"
        ):
            continue
        seen.add(key)
        verified += 1
        defects = job.get("defects")
        claims = job.get("findings")
        if not isinstance(claims, list):
            legacy += 1
        elif isinstance(defects, list) and len(defects) == len(claims):
            if any(key in defect["observations"] for defect in defects):
                represented += 1
        else:
            try:
                claim = j.original_answer(root, run)[obs["index"]]
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                IndexError,
            ):
                legacy += 1
                continue
            public = claims + [
                item["related"] for item in claims if item.get("related")
            ]
            same = [
                item
                for item in public
                if (item["path"], item["line"]) == (claim["path"], claim["line"])
            ]
            if any(item["detail"] == claim["detail"] for item in same):
                represented += 1
            elif same:
                collisions += 1
    return dict(
        verified=verified,
        represented=represented,
        legacy_collisions=collisions,
        unlinked=verified - represented - legacy - collisions,
        legacy_unknown=legacy,
    )


def resolve(root, state):
    yield from resolve_jobs(audits.records(root), state["items"])


def resolve_jobs(jobs, items):
    for key, kind, job, run in audits.eligible(jobs):
        item = items.get(key)
        if (
            kind == "audit"
            and item
            and family(job) == item["family"]
            and job["head"] == item["head"]
            and binding(job, run) == item["binding"]
        ):
            yield key, job, run


def score(root, items, resolved, costs):
    missing = positive = clean = matched = 0
    caught = false_alert = communicated = targets = found = 0
    pass_hits = pass_false_alerts = dropped = rescued = 0
    prices = []
    seconds = []
    for key, item in items.items():
        if key not in resolved:
            missing += 1
            continue
        job, run = resolved[key]
        prices.append(costs.get(key))
        seconds.append(run.get("seconds"))
        try:
            claims = j.original_answer(root, run)
            if "match" not in item:
                continue
            for name, rows in (("report", job["findings"]), ("pass", claims)):
                validate_match(
                    ",".join(item["match"][name]),
                    item["truth"],
                    len(item["proof"]),
                    rows,
                )
        except (ValueError, KeyError, OSError, TypeError, AttributeError):
            missing += 1
            continue
        matched += 1
        report = item["match"]["report"]
        original = item["match"]["pass"]
        if item["truth"] == "clean":
            clean += 1
            pass_false_alerts += original == ["false-alert"]
            false_alert += report == ["false-alert"]
        else:
            positive += 1
            for first, final in zip(original, report, strict=True):
                pass_hits += first != "absent"
                dropped += first != "absent" and final == "absent"
                rescued += first == "absent" and final != "absent"
            targets += len(report)
            hits = len(report) - report.count("absent")
            found += hits
            caught += hits == len(report)
            if job["status"] == "posted":
                communicated += hits
    n = len(items)
    done = matched == n and n > 0
    return dict(
        families=n,
        matched=matched,
        pending=n - matched,
        missing=missing,
        positive=positive,
        clean=clean,
        targets=targets,
        found=found,
        pass_hits=pass_hits,
        pass_false_alerts=pass_false_alerts,
        dropped=dropped,
        rescued=rescued,
        communicated=communicated,
        verified_per_100=100 * communicated / n if done else None,
        recall=ev.ratio(caught, positive) if done else None,
        recall_95=ev.interval(caught, positive) if done else None,
        false_alert_rate=ev.ratio(false_alert, clean) if done else None,
        false_alert_95=ev.interval(false_alert, clean) if done else None,
        enough_evidence=bool(done and min(positive, clean) >= MIN_FAMILIES),
        sampled_pass_seconds=(
            sum(seconds)
            if n and len(seconds) == n and all(map(ev.duration, seconds))
            else None
        ),
        sampled_pass_usd=(
            sum(prices)
            if n
            and len(prices) == n
            and all(type(x) in (float, int) and 0 <= x <= 1e9 for x in prices)
            else None
        ),
    )


def validate_match(value, truth, count, claims):
    if truth == "clean":
        if value not in ("clean", "false-alert") or (
            not claims and value == "false-alert"
        ):
            raise ValueError("expected a scoped clean decision")
        return [value]
    rows = value.split(",")
    indices = [r for r in rows if r != "absent"]
    if (
        len(rows) != count
        or len(set(indices)) != len(indices)
        or any(
            not r.isascii()
            or not r.isdecimal()
            or r.startswith("0")
            or int(r) > len(claims)
            for r in indices
        )
    ):
        raise ValueError("expected one distinct claim index or absent per target")
    return rows


def command(root, args):
    if args == ["backtest"]:
        return backtest(root)
    with (root / "family-audits.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load(root)
        items = state["items"]
        resolved = {key: (job, run) for key, job, run in resolve(root, state)}
        if not args or args[:1] == ["benchmark"]:
            path = root / "audit-costs.json"
            costs = json.loads(path.read_text()) if path.is_file() else {}
            if not isinstance(costs, dict):
                raise ValueError("expected per-pass USD costs")
            if args:
                cohort = {k: v for k, v in items.items() if v["lane"] == "holdout"}
                if (
                    len(args) != 2
                    or not args[1].isdecimal()
                    or not 1 <= int(args[1]) <= len(cohort)
                ):
                    raise ValueError("expected an available holdout size")
                # Append order is fixed, even if later reviews or grades change.
                frozen = dict(islice(cohort.items(), int(args[1])))
                return dict(
                    benchmark=audits.fingerprint(
                        [[k, v["binding"]] for k, v in frozen.items()]
                    ),
                    **score(root, frozen, resolved, costs),
                )
            result = {
                name: score(
                    root,
                    {k: v for k, v in items.items() if v["lane"] == name},
                    resolved,
                    costs,
                )
                for name in ("discovery", "holdout")
            }
            import autogrades

            config = root / "settings.json"
            repos = json.loads(config.read_text()).get("repos", {}) if config.is_file() else {}
            result["holdout"]["automatic"], _ = automatic(
                root, holdout_items(state), resolved, repos,
                autogrades.load(root).get("controls", {}), j.latest(j.history(root)),
            )
            result["eligible"] = sum(v != "historical" for v in state["seen"].values())
            return result
        if args == ["queue"]:
            return [
                dict(
                    id=key,
                    stage="match" if "truth" in row else "blind",
                    **j.pass_scope(*resolved[key]),
                )
                for key, row in items.items()
                if key in resolved and "match" not in row
            ]
        if len(args) < 2 or args[1] not in resolved:
            raise ValueError("expected a current family audit ID")
        action, key, *values = args
        item = items[key]
        job, run = resolved[key]
        if (
            action == "lock"
            and len(values) == 3
            and values[-1] == "confirm"
            and "truth" not in item
        ):
            truth, proof, _ = values
            tokens = proof.split(",")
            if (
                truth not in ("positive", "clean")
                or len(tokens) > 100
                or len(tokens) != len(set(tokens))
                or (truth == "clean" and len(tokens) != 1)
                or not all(j.HEX.fullmatch(t) for t in tokens)
            ):
                raise ValueError(
                    "expected distinct SHA-256 commitments to independent checks"
                )
            item.update(truth=truth, proof=tokens)
        elif "truth" in item and "match" not in item:
            claims = j.original_answer(root, run)
            if action == "reveal" and not values:
                return dict(
                    truth=item["truth"],
                    proof=item["proof"],
                    claims=claims,
                    report=job["findings"],
                )
            if action != "match" or len(values) != 3 or values[-1] != "confirm":
                raise ValueError("expected a confirmed match")
            item["match"] = {
                name: validate_match(value, item["truth"], len(item["proof"]), rows)
                for name, value, rows in (
                    ("pass", values[0], claims),
                    ("report", values[1], job["findings"]),
                )
            }
        else:
            raise ValueError("expected a blind lock followed by a single comparison")
        audits.store(root, state, FILE)
        return dict(recorded=action)


# Derived evidence is deliberately separate from blind commitments and rates.
METRICS = (
    "families", "clean", "false_alerts", "caught", "missed", "unscored",
    "pass_hits", "pass_false_alerts", "repair_catches", "peer_misses",
)


def holdout_items(state):
    return {k: v for k, v in state["items"].items() if v["lane"] == "holdout"}


def contract(repo, base, head, files):
    """Choose one objective scope without consulting either reviewer's output."""
    import autogrades
    import re

    if files == 2:
        pin = autogrades.pin_contract(repo, base, head, independent=True)
        if pin:
            return pin
    git = autogrades.git_reader(repo)
    raw = git(
        "diff-tree", "--raw", "-r", "--no-renames", "--no-ext-diff",
        "--no-textconv", "--no-commit-id", "--no-abbrev", "-z", base, head,
        "--", ":(glob)**/package.json", ":(glob)**/package-lock.json",
    )
    # A single modified strict manifest, never a symlink, new file or deletion.
    match = re.fullmatch(
        rb":100644 100644 ([0-9a-f]{40}) ([0-9a-f]{40}) M\x00([^\x00]+)\x00", raw
    )
    if not match:
        return None
    path = match[3].decode()
    for i, blob in enumerate(match.groups()[:2]):
        if int(git("cat-file", "-s", blob.decode())) > 65536:
            return None
        data = git("cat-file", "blob", blob.decode()).decode("utf-8-sig")
        try:
            parsed = json.loads(data, object_pairs_hook=autogrades.unique)
            # Noncanonical constants, duplicate keys and non-object manifests
            # are outside this check. Do not turn parser limits into defects.
            json.dumps(parsed, allow_nan=False)
            if not isinstance(parsed, dict):
                return None
            broken = False
        except json.JSONDecodeError:
            if not i:
                return None
            broken = True
    return broken, [
        audits.fingerprint([path, phrase + end])
        for phrase in ("Invalid JSON", "Malformed JSON")
        for end in ("", ".")
    ]


def contract_vote(phrases, claims):
    """Require an exact assertion about the checked path, never a keyword hit."""
    import publish

    if not claims:
        return False
    if len(claims) != 1 or claims[0].get("related"):
        return None
    claim = claims[0]
    detail = claim["detail"]
    mechanism = publish.semantics(detail)["mechanism"]
    for assertion in (detail, mechanism):
        if assertion and audits.fingerprint([claim["path"], assertion]) in phrases:
            return True
    return None


def automatic(root, draws, resolved, repos, prior, decisions, *, refresh=False):
    """Bound the worker's Git work. CLI reads revalidate evidence without Git."""
    import autogrades as auto
    import subprocess

    counts = dict.fromkeys(METRICS, 0)
    counts["families"] = counts["unscored"] = len(draws)
    cache = {}
    deadline = time.monotonic() + 1
    remaining = 12
    for key, item in draws.items():
        if key not in resolved or "truth" in item or key in decisions:
            continue
        job, run = resolved[key]
        try:
            if not auto.eligible(job, set()) or job.get("reuse") or job.get("evidence_retry"):
                continue
            # This separate, selected signal can never confer independent credit.
            if any(auto.repair(row, decisions, job["head"]) for p in job["passes"]
                   for row in p["observations"]):
                grade = auto.derive(root, job, decisions, None).get(key, {})
                counts["repair_catches"] += grade.get("label") == "caught"
                counts["peer_misses"] += grade.get("label") == "missed"
            base, repo = job.get("merge_base"), repos.get(job["repo"])
            scope = job.get("scope") or {}
            if (
                not repo or not j.SHA.fullmatch(base or "") or base == job["head"]
                or job.get("chunks") != 1 or run["chunk"] != 1
                or scope.get("mode") != "full"
                or not 1 <= scope.get("files", 0) <= 100
            ):
                continue
            token = audits.fingerprint(["contract-v1", repo, item["binding"]])
            entry = prior.get(token)
            if type(entry) is int and entry > time.time():
                cache[token] = entry
                continue
            if token not in prior or type(entry) is int:
                if not refresh or remaining <= 0 or time.monotonic() >= deadline:
                    continue
                remaining -= 1
                try:
                    entry = contract(repo, base, job["head"], scope["files"])
                except auto.ERRORS + (subprocess.SubprocessError,):
                    cache[token] = int(time.time()) + 3600
                    continue
            cache[token] = entry
            if entry is None:
                continue
            broken, phrases = entry
            if (
                type(broken) is not bool or not isinstance(phrases, list)
                or len(phrases) != 4 or not all(j.HEX.fullmatch(t) for t in phrases)
            ):
                continue
            # Silence only counts within an independently established contract.
            # Unrelated or paraphrased claims cannot safely prove a miss.
            original = contract_vote(phrases, j.original_answer(root, run))
            final = contract_vote(phrases, job["findings"])
            if original is None or final is None:
                continue
            counts["pass_hits" if broken else "pass_false_alerts"] += original
            if broken:
                label = "caught" if final else "missed"
            else:
                label = "false_alerts" if final else "clean"
            counts[label] += 1
            counts["unscored"] -= 1
        except auto.ERRORS:
            continue
    return counts, cache
