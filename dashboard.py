"""Small shared read model for the terminal, Waybar, and macOS menu bar."""

from datetime import datetime, timezone
import json
import math
import time

from publish import pass_summary


def read(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def duration(seconds):
    minutes = max(0, int(seconds // 60))
    if minutes >= 1440:
        return f"{minutes//1440}d {minutes//60%24}h"
    if minutes >= 60:
        return f"{minutes//60}h {minutes%60:02}m"
    return f"{minutes}m" if minutes else "<1m"


def signal_rows(name, signal, now):
    label = name.replace(":", " · ")
    rows = []
    for key, remaining, reset in signal.get("windows", []):
        window = {
            "10080": "week",
            "300": "5h",
            "gemini-weekly": "week",
            "gemini-5h": "5h",
        }.get(str(key), str(key))
        hint = (
            f"resets in {duration(reset-now)}"
            if reset and reset > now
            else "refresh needed" if reset else ""
        )
        rows.append(
            dict(
                label=label,
                window=window,
                remaining=remaining,
                hint=hint,
                reason=signal["reason"],
            )
        )
    if not rows:
        rows.append(
            dict(
                label=label,
                window="",
                remaining=None,
                hint="",
                reason=signal.get("reason", "refresh quotas"),
            )
        )
    return rows


def provider_rows(name, entry, signal, stamp, now):
    """Keep recent review health separate from the current quota decision."""
    if entry.get("checked_at", 0) > stamp:
        signal = entry["last"]
        stamp = entry["checked_at"]
    until = max(entry.get("until", 0), signal.get("until", 0))
    if until > now:
        reason = (
            entry.get("reason") if entry.get("until") == until else signal.get("reason")
        )
        if not signal.get("windows") or signal.get("until") != until:
            signal = dict(until=until, reason=reason or "cooldown")
        local = datetime.fromtimestamp(until).astimezone().strftime("%a %H:%M:%S %Z")
        seconds = until - now
        wait = f"{math.ceil(seconds)}s" if seconds < 60 else duration(round(seconds))
        eligibility = f"Recheck after {local} (in {wait})"
    elif until and stamp <= until:
        signal = dict(reason="cooldown ended")
        eligibility = "Refresh needed"
    elif any(reset and reset <= now for _, _, reset in signal.get("windows", [])):
        signal = dict(reason="quota window ended")
        eligibility = "Refresh needed"
    elif signal.get("weight", 0) > 0:
        eligibility = "Eligible at last check"
    elif signal.get("reason") == "login unavailable":
        eligibility = "Check sign-in with cuttlecouncil doctor"
    else:
        eligibility = "Awaiting a fresh check"

    rows = signal_rows(name, signal, now)
    last = entry.get("last_success")
    count = entry.get("failures", 0)
    health = dict(eligibility=eligibility, blocked=signal.get("weight", 0) <= 0)
    if "last_duration" in entry:
        success = (
            f"Last success {duration(now-last)} ago" if last else "No recorded success"
        )
        health["summary"] = f"{success} · Last call {entry['last_duration']}s"
        if failure := entry.get("last_failure"):
            streak = (
                f"{count} consecutive failure{'s' if count != 1 else ''}"
                if count
                else "Recovered"
            )
            if signal.get("reason") == f"{failure} ({entry['last_duration']}s)":
                # The active hold already labels this failure and its duration.
                health.update(summary=success, failure=streak)
            else:
                health["failure"] = f"{streak} · {failure}"
    quota = entry.get("last_quota")
    if (
        quota
        and "remaining" not in signal
        and signal.get("reason") != "login unavailable"
    ):
        health["stale"] = (
            f"Stale quota · {quota['remaining']:.0%} left {duration(now-quota['time'])} ago"
        )
    # One summary per selection, even for models with several quota windows.
    rows[-1]["health"] = health
    return rows


def phase(job):
    if job["status"] == "queued" and job.get("poll_deferred"):
        return "poll"
    if job["status"] == "queued" and job.get("ci_deferred") and not job.get("chunks"):
        return "ci"
    return {
        "queued": "queue",
        "running": "review",
        "pending-post": "publish",
        "waiting": "provider",
    }.get(job["status"])


def progress(job, now):
    current = phase(job)
    if current:
        reason = {
            "ci": "CI grace",
            "poll": "Waiting for GitHub poll",
            "queue": "Awaiting worker",
            "review": "Review in progress",
            "publish": "Publishing receipt",
            "provider": "Waiting for quota or login",
        }[current]
        delay = job.get("retry_after", 0) - now
        if delay > 0:
            return f"{reason} · retry in {duration(delay)}"
        return f"{reason} · {duration(now - job.get('updated', now))}"
    seconds = job.get("seconds", {})
    return " · ".join(
        f"{label} {duration(seconds[key])}"
        for key, label in (
            ("queue", "Queue"),
            ("ci", "CI"),
            ("model", "CLI"),
            ("provider", "Hold"),
            ("publish", "Post"),
        )
        if seconds.get(key)
    )


def snapshot(root, config):
    now = time.time()
    health = read(root / "health.json")
    signals = read(root / "quota.json")
    state = read(root / "routing.json")
    jobs = sorted(
        (root / "jobs").glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True
    )
    recent = []
    active = 0
    for path in jobs:
        job = read(path)
        status = job["status"]
        if status in ("baseline", "superseded"):
            continue
        active += status in ("queued", "running", "pending-post", "waiting")
        slug = config["slugs"].get(job["repo"])
        if slug and len(recent) < 5:
            plan = job.get("plan", {})
            recent.append(
                dict(
                    label=f"{job['repo']} #{job['number']}",
                    status=status,
                    detail=" · ".join(
                        filter(
                            None,
                            [
                                (
                                    pass_summary(job)
                                    if status
                                    in ("posted", "clear", "findings", "pending-post")
                                    else ""
                                ),
                                (
                                    "Follow-up"
                                    if job.get("scope", {}).get("mode") == "incremental"
                                    else ""
                                ),
                                progress(job, now),
                                plan.get("depth"),
                                ", ".join(
                                    dict.fromkeys(
                                        p.split(":")[0]
                                        for p in job.get("reviewers", [])
                                    )
                                ),
                                ", ".join(plan.get("reasons", [])),
                            ],
                        )
                    ),
                    url=f"https://github.com/{slug}/pull/{job['number']}",
                )
            )
    paused = (root / "paused").exists()
    poll = health.get("time", 0)
    failed = sum(type(v) is not int for v in health.get("eligible", {}).values())
    status = (
        "paused"
        if paused
        else (
            "poll error"
            if failed
            else (
                "no poll"
                if not poll
                else (
                    "stale"
                    if now - poll > 600 and not active
                    else "busy" if active else "idle"
                )
            )
        )
    )
    day = datetime.now(timezone.utc).date().isoformat()
    ledger = root / (day + ".attempts")
    attempts = len(ledger.read_text().splitlines()) if ledger.exists() else 0
    stamp = signals.get("time", 0)
    rows = []
    for name in config["providers"]:
        entry = state.get(name, {})
        signal = signals.get("providers", {}).get(name, {})
        rows.extend(provider_rows(name, entry, signal, stamp, now))
    return dict(
        status=status,
        reserve=config.get("reserve", 0.10),
        paused=paused,
        active=active,
        subtitle=f"{attempts} calls today (UTC) · {'posting on' if config.get('post_findings') else 'local only'}",
        poll=f"Last poll {duration(now-poll)} ago" if poll else "No poll yet",
        quota_age=(
            f"Quota snapshot {duration(now-stamp)} ago"
            if stamp
            else "No quota snapshot"
        ),
        rows=rows,
        recent=recent,
    )


def render(data):
    lines = [
        f"CuttleCouncil · {data['status']} · {data['active']} pending",
        data["subtitle"],
        data["poll"],
        "",
        data["quota_age"],
    ]
    for row in data["rows"]:
        value = row["remaining"]
        bar = ""
        if value is not None:
            n = round(value * 10)
            bar = "█" * n + "░" * (10 - n) + f" {value:.0%} left"
        lines.append(
            "  ".join(
                filter(
                    None, [row["label"], row["window"], bar, row["reason"], row["hint"]]
                )
            )
        )
        health = row.get("health", {})
        for key in ("eligibility", "summary", "failure", "stale"):
            if health.get(key):
                lines.append("  " + health[key])
    lines.append("")
    lines.extend(f"{j['label']}  {j['status']}  {j['detail']}" for j in data["recent"])
    return "\n".join(lines).strip()


def waybar(data):
    return dict(
        text=f"🦑 {data['active'] or data['status']}",
        tooltip=render(data),
        **{"class": data["status"].replace(" ", "-")},
    )
