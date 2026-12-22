"""Small shared read model for the terminal, Waybar, and macOS menu bar."""

from datetime import datetime, timezone
import json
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
        until = signal.get("until", 0)
        hint = f"retry in {duration(until-now)}" if until > now else ""
        rows.append(
            dict(
                label=label,
                window="",
                remaining=None,
                hint=hint,
                reason=signal.get("reason", "refresh quotas"),
            )
        )
    return rows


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
        if entry.get("until", 0) > now:
            signal = dict(until=entry["until"], reason=entry["reason"])
        rows.extend(signal_rows(name, signal, now))
    return dict(
        status=status,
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
    lines.append("")
    lines.extend(f"{j['label']}  {j['status']}  {j['detail']}" for j in data["recent"])
    return "\n".join(lines).strip()


def waybar(data):
    return dict(
        text=f"🦑 {data['active'] or data['status']}",
        tooltip=render(data),
        **{"class": data["status"].replace(" ", "-")},
    )
