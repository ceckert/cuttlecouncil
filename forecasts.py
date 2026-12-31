"""Bounded local review-duration backtests. No dispatch or policy dependency."""

from collections import defaultdict
import json
from statistics import mean, median
import time
from typing import NamedTuple

import audits
import evaluation as ev

DAY = 86400
MAX_FAMILIES = 5000
MIN_TRAIN = 8
MIN_TEST = 20
ERRORS = (
    OSError,
    TypeError,
    ValueError,
    KeyError,
    AttributeError,
    OverflowError,
    RecursionError,
)


class Observation(NamedTuple):
    repo: str
    head: str
    done: int
    arrival: float
    seats: int
    chunks: int
    seconds: float


def model(train):
    """Use the same estimator for each historical fold and the current UI."""
    repos, panels, local = defaultdict(list), defaultdict(list), defaultdict(list)
    pooled = []
    for r in train:
        repos[r.repo].append(r.seconds)
        cost = r.seconds / r.chunks
        pooled.append(cost)
        panels[r.seats].append(cost)
        local[r.repo, r.seats].append(cost)

    def stats(values):
        return len(values), median(values)

    by_repo = {k: median(v) for k, v in repos.items() if len(v) >= MIN_TRAIN}
    overall = median(r.seconds for r in train)
    by_panel = {k: stats(v) for k, v in panels.items() if len(v) >= MIN_TRAIN}
    by_pair = {k: stats(v) for k, v in local.items() if len(v) >= MIN_TRAIN}
    global_rate = stats(pooled)

    def forecast(repo, seats):
        pool = by_pair.get((repo, seats), by_panel.get(seats, global_rate))
        return by_repo.get(repo, overall), pool

    return forecast


def status(row):
    if row["reviews"] < MIN_TEST or row["folds"] < 2:
        return "insufficient"
    if row["mae"] > row["baseline"] or row["p90"] > row["baseline_p90"]:
        return "regressed"
    return "promising" if row["mae"] < row["baseline"] else "mixed"


def routing(row):
    if row["lost_verified"]:
        return "regressed"
    if row["lost"]:
        return "review"
    if row["full"] - row["proposed"] < MIN_TEST or not row["trial_verified"]:
        return "insufficient"
    return "shadow"


def summarize(repo, scores, folds, latest, trial):
    old = [a for a, _ in scores]
    new = [b for _, b in scores]
    profiles = []
    if latest:
        for seats in range(1, len(ev.ROLES) + 1):
            _, (samples, rate) = latest(repo, seats)
            profiles.append(dict(seats=seats, samples=samples, per_chunk=rate))
    # Historical pairs describe contribution. Only predeclared trials can
    # measure the cost or losses of the proposed specialist omission.
    row = dict(
        repo=repo,
        reviews=len(scores),
        folds=len(folds),
        baseline=round(mean(old), 2) if old else None,
        baseline_p90=round(ev.p90(old), 2) if old else None,
        mae=round(mean(new), 2) if new else None,
        p90=round(ev.p90(new), 2) if new else None,
        panels=profiles,
        paired=trial.get("paired", 0),
        verified=trial.get("all_verified", 0),
        specialist_verified=trial.get("specialist_verified", 0),
        trials=trial.get("reviews", 0),
        trial_verified=trial.get("verified", 0),
        full=trial.get("full", 0),
        proposed=trial.get("proposed", 0),
        lost=trial.get("lost", 0),
        lost_verified=trial.get("lost_verified", 0),
        costed=trial.get("costed", 0),
        calls=trial.get("calls", 0),
        seconds=trial.get("seconds", 0),
        costed_verified=trial.get("costed_verified", 0),
    )
    return row


class Study:
    """Observe already eligible records from the automatic worker's single scan."""

    def __init__(self, now):
        self.now = int(now)
        self.rows = {}
        self.overflow = False
        self.protected = set()
        self.heads = set()

    def exclude(self, job):
        """Protect other revisions and identical commits under another PR."""
        if len(self.heads) >= MAX_FAMILIES or len(self.protected) >= MAX_FAMILIES:
            self.overflow = True
            return
        if type(job.get("number")) is int and isinstance(job.get("repo"), str):
            self.protected.add((job["repo"], job["number"]))
        if isinstance(job.get("head"), str):
            self.heads.add(job["head"])

    def observe(self, job, runs):
        try:
            key = job["repo"], job["number"]
            done = job["updated"]
            if type(done) is not int or not 0 <= self.now - done < 14 * DAY:
                return
            order = done, job["head"]
            if key in self.rows and self.rows[key][0] <= order:
                return
            if key not in self.rows and len(self.rows) >= MAX_FAMILIES:
                self.overflow = True
                return
            # Never replace an unsuitable first review with a faster repeat.
            self.rows[key] = order, None
            chunks = job["chunks"]
            roles = [s["role"] for s in job["plan"]["seats"]]
            if (
                job["scope"]["mode"] != "full"
                or job.get("reuse")
                or job.get("evidence_retry")
                or type(chunks) is not int
                or not 1 <= chunks <= 36
                or not roles
                or len(set(roles)) != len(roles)
                or any(role not in ev.ROLES for role in roles)
                or len(runs) != len(job["passes"])
                or [(r["chunk"], r["role"]) for r in runs]
                != [(i, role) for i in range(1, chunks + 1) for role in roles]
                or any(
                    r["verified"] is not True or r["cached"] is not False for r in runs
                )
            ):
                return
            total = ev.timing_summary([job])["total"]["median"]
            seconds = job["seconds"]["review"]
            if not seconds or not ev.duration(total):
                return
            # The five-second margin around reconstructed arrival prevents
            # timestamps rounded to seconds crossing into a later fold.
            self.rows[key] = order, Observation(
                job["repo"],
                job["head"],
                done,
                done - total - 5,
                len(roles),
                chunks,
                seconds,
            )
        except ERRORS:
            return

    def snapshot(self, config, trials, heads):
        if self.overflow:
            return None
        names = {k for k in config.get("slugs", {}) if ev.token(k)}
        rows = []
        seen = self.heads.union(heads)
        eligible = (
            item for key, item in self.rows.items() if key not in self.protected
        )
        for _, row in sorted(eligible, key=lambda x: x[0]):
            if row and row.head not in seen and row.repo in names:
                seen.add(row.head)
                rows.append(row)
        scores, folds = defaultdict(list), defaultdict(set)
        today = self.now // DAY * DAY
        for start in range(today - 4 * DAY, today + DAY, DAY):
            train = [r for r in rows if start - 2 * DAY <= r.done < start]
            if len(train) < MIN_TRAIN:
                continue
            forecast = model(train)
            for r in rows:
                if start <= r.arrival < start + DAY:
                    baseline, (_, rate) = forecast(r.repo, r.seats)
                    scores[r.repo].append(
                        (abs(baseline - r.seconds), abs(rate * r.chunks - r.seconds))
                    )
                    folds[r.repo].add(start)
        recent = [r for r in rows if self.now - 2 * DAY <= r.done < self.now]
        latest = model(recent) if len(recent) >= MIN_TRAIN else None
        return dict(
            updated=self.now,
            sample=audits.fingerprint(sorted(heads)),
            repositories=[
                summarize(repo, scores[repo], folds[repo], latest, trials.get(repo, {}))
                for repo in sorted(names)
            ],
        )


def count(value):
    ev.check(type(value) is int and 0 <= value < 2**53)
    return value


def report(root, config=None):
    """Allowlist dashboard fields. Never return records or sample identifiers."""
    import autogrades

    try:
        if config is None:
            config = json.loads((root / "settings.json").read_text())
        cached = autogrades.load(root)["forecasts"]
        updated = count(cached["updated"])
        ev.check(0 <= time.time() - updated < 3600)
        batch = audits.load(root)
        heads = {item["head"] for item in batch["items"]} if batch else set()
        ev.check(cached["sample"] == audits.fingerprint(sorted(heads)))
        rows = []
        names = sorted(k for k in config["slugs"] if ev.TOKEN.fullmatch(k))
        for name, raw in zip(names, cached["repositories"], strict=True):
            ev.check(name == raw["repo"])
            row = dict(repo=name, panels=[])
            for key in (
                "costed",
                "seconds",
                "calls",
                "costed_verified",
                "reviews",
                "folds",
                "paired",
                "specialist_verified",
                "verified",
                "trials",
                "trial_verified",
                "full",
                "proposed",
                "lost",
                "lost_verified",
            ):
                row[key] = count(raw[key])
            ev.check(
                row["folds"] <= min(5, row["reviews"])
                and row["reviews"] <= MAX_FAMILIES
            )
            ev.check(row["specialist_verified"] <= row["verified"])
            ev.check(row["costed"] <= min(row["paired"], row["calls"], row["seconds"]))
            ev.check(row["costed_verified"] <= row["verified"])
            ev.check(
                row["costed"]
                or not (row["costed_verified"] or row["calls"] or row["seconds"])
            )
            row["per_100_calls"] = ev.ratio(row["costed_verified"] * 100, row["calls"])
            row["per_minute"] = ev.ratio(row["costed_verified"] * 60, row["seconds"])
            ev.check(row["lost_verified"] <= row["trial_verified"] <= row["verified"])
            ev.check(row["lost_verified"] <= row["lost"])
            ev.check(row["trials"] <= row["paired"] and row["proposed"] <= row["full"])
            for key in ("baseline", "baseline_p90", "mae", "p90"):
                value = raw[key]
                if row["reviews"]:
                    ev.check(type(value) in (int, float) and 0 <= value <= DAY * 36)
                else:
                    ev.check(value is None)
                row[key] = value
            ev.check(len(raw["panels"]) <= len(ev.ROLES))
            for i, panel in enumerate(raw["panels"], 1):
                n, rate = count(panel["samples"]), panel["per_chunk"]
                ev.check(count(panel["seats"]) == i and MIN_TRAIN <= n <= MAX_FAMILIES)
                ev.check(ev.duration(rate) and rate > 0)
                row["panels"].append(dict(seats=i, samples=n, per_chunk=rate))
            rows.append(dict(row, status=status(row), routing=routing(row)))
        return dict(updated=updated, repositories=rows)
    except ERRORS:
        return None


def estimate(report, job):
    """Total review-phase forecast only, never time remaining or a dispatch hint."""
    try:
        if not report or job["status"] != "running" or job["scope"]["mode"] != "full":
            return None
        chunks, seats = job["chunks"], len(job["plan"]["seats"])
        if (
            job.get("reuse")
            or job.get("evidence_retry")
            or type(chunks) is not int
            or not 1 <= chunks <= 36
        ):
            return None
        for row in report["repositories"]:
            if row["repo"] == job["repo"] and row["status"] == "promising":
                for panel in row["panels"]:
                    seconds = panel["per_chunk"] * chunks
                    if panel["seats"] == seats and ev.duration(seconds):
                        return dict(
                            seconds=max(1, round(seconds)),
                            samples=panel["samples"],
                            mae=row["mae"],
                        )
    except ERRORS:
        return None
