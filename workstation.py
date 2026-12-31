"""Local presentations of the snapshot. No PR contents, server or remote assets."""

from datetime import datetime, timezone
from html import escape


def forecasts_for(root, config):
    try:
        import forecasts

        return forecasts.report(root, config)
    except (
        ImportError,
        OSError,
        AttributeError,
        TypeError,
        KeyError,
        ValueError,
        OverflowError,
    ):
        return None


def attach_estimate(row, job, report):
    if (
        not report
        or job.get("status") != "running"
        or not job.get("live", {}).get("total")
    ):
        return
    try:
        import forecasts

        value = forecasts.estimate(report, job)
        if value:
            row["forecast"] = (
                f"Estimated review {value['seconds']}s · {value['samples']} samples"
                f" · mean error {value['mae']:.0f}s"
            )
    except (
        ImportError,
        OSError,
        AttributeError,
        TypeError,
        KeyError,
        ValueError,
        OverflowError,
    ):
        return


def rank(work, candidates, scheduler):
    if scheduler and candidates:
        for n, path in enumerate(
            scheduler([(v[0], p) for p, v in candidates.items()], 0), 1
        ):
            candidates[path][1]["position"] = n
    work.sort(
        key=lambda row: (
            row["status"] != "running",
            row.get("position", float("inf")),
            row["updated"],
            row["label"],
        )
    )


def count(data):
    running = sum(j["status"] == "running" for j in data.get("jobs", []))
    return f"{running} running · {data['active'] - running} pending"


def queue_lines(data):
    work = data.get("jobs", [])
    limit = max(5, sum(j["status"] == "running" for j in work))
    for job in work[:limit]:
        order = f"~{job['position']}  " if "position" in job else ""
        yield order + "  ".join(
            filter(
                None, (job["label"], job["stage"], job["detail"], job.get("forecast"))
            )
        )
    if len(work) > limit:
        yield f"+{len(work)-limit} more · see snapshot"


def seconds(value):
    return "—" if value is None else f"{value:.0f}s"


def summary(period):
    n = period["timed"]
    wait = period.get("ci_seconds")
    code = period["code"]
    initial = period["covered"] + period.get("partial", 0)
    late = period.get("late_full", 0) + period.get("late_partial", 0)
    return (
        str(period["reviews"]),
        seconds(period["median"]),
        seconds(period["p90"]),
        seconds(wait / n if n and wait is not None else None),
        f"{initial}/{code}" if code else "—",
        f"+{late}" if code else "—",
        f"{period['calls']/period['metered']:.1f}" if period["metered"] else "—",
    )


LABELS = ("Reviews", "Median", "P90", "CI mean", "Line data", "Late", "Calls / review")


def comparisons(data):
    evidence = (data.get("performance") or {}).get("evidence") or {}
    return (evidence.get("ci_rollout") or {}).get("repositories", [])


def research(data):
    for r in (data.get("forecasts") or {}).get("repositories", []):
        yield (
            r["repo"],
            f"Forecast error · baseline {seconds(r['baseline'])} → candidate {seconds(r['mae'])}"
            f" · {r['reviews']} reviews · {r['status']}",
            (
                f"Specialist-only verified findings {r['specialist_verified']}/{r['verified']}"
                if r["verified"]
                else "No verified paired findings"
            ),
            (
                f"Shadow passes {r['full']} → {r['proposed']} · {r['lost_verified']} verified findings at risk"
                if r["trials"]
                else "Awaiting paired trials"
            ),
            (
                (
                    f"{r['per_100_calls']:.1f} verified findings per 100 calls · "
                    f"{r['per_minute']:.2f} per review minute · {r['costed']} paired reviews"
                )
                if r.get("per_100_calls") is not None
                and r.get("per_minute") is not None
                else "No metered comparison yet"
            ),
        )


def text(data):
    if comparisons(data):
        yield "CI rollout · before → after · partial windows until complete"
    for r in comparisons(data):
        a, b = (summary(r[k]) for k in ("previous", "current"))
        yield f"{r['repo']} · {r['direction']} · {a[0]} → {b[0]} reviews"
        yield f"  Median {a[1]} → {b[1]} · CI mean {a[3]} → {b[3]} · line data {a[4]} ({a[5]} late) → {b[4]} ({b[5]} late)"
    for repo, error, specialists, trial, cost in research(data):
        yield f"{repo} · {error}"
        yield f"  {specialists} · {trial}"
        yield f"  {cost}"


STYLE = """
:root{color-scheme:light dark;--bg:light-dark(#f3f7f8,#10191c);--card:light-dark(white,#19282d);
--fg:light-dark(#152e38,#effafa);--sub:light-dark(#47626b,#bad1d9);
--line:light-dark(#d7e3e5,#345158);--accent:light-dark(#006e6c,#51dacc)}
body{font:15px/1.48 system-ui,sans-serif;font-variant-numeric:tabular-nums;color:var(--fg);background:var(--bg);margin:0}
main{max-width:960px;margin:auto;padding:4vw}h1,h2,h3,p{margin:0}h1{font-size:1.7rem;letter-spacing:-.04em}
h2{font-size:1.2rem;margin-top:24px}h3{font-size:1rem}p,time,th{color:var(--sub)}
header,article,details{background:var(--card);padding:18px;border-radius:14px;margin-top:12px;border:1px solid var(--line)}
header,.title{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
strong,summary{color:var(--accent)}summary{cursor:pointer;font-weight:600}small,time{font-size:.85rem}
table{border-collapse:collapse;width:100%;font-size:14px;margin:10px 0}td,th{padding:7px 4px;text-align:right;border-bottom:1px solid var(--line)}
th{font-weight:500}th:first-child{text-align:left}tr:last-child td{font-weight:600}
.scroll{overflow:auto}progress{accent-color:var(--accent);width:100%}li{padding:3px}article,details{break-inside:avoid}
@media(max-width:600px){main{padding:12px}article,header,details{padding:12px}th,td{white-space:nowrap}}
"""


def html(data):
    """A point-in-time HTML document for private viewing on any desktop."""
    now = datetime.now(timezone.utc).strftime("%b %d, %Y · %H:%M UTC")
    parts = [
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">""",
        f"<title>CuttleCouncil · Review performance</title><style>{STYLE}</style><main>",
        f"<header><div><h1>CuttleCouncil</h1><time>Local snapshot · {now}</time></div>"
        f"<div><strong>{count(data)}</strong><p>{escape(data['status'])} · {escape(data['poll'])}</p></div></header>",
    ]
    if data.get("jobs"):
        parts.append("<h2>Active queue</h2><article>")
        for job in data["jobs"]:
            prefix = f"~{int(job['position'])} · " if "position" in job else ""
            parts.append(
                f"<h3>{prefix}{escape(job['label'])} · {escape(job['stage'])}</h3>"
            )
            for field in ("detail", "decision", "forecast"):
                if job.get(field):
                    parts.append(f"<p>{escape(job[field])}</p>")
        parts.append("</article>")
    attention = (
        data.get("holds", []) + data.get("blocked", []) + data.get("deliveries", [])
    )
    if attention:
        parts.append("<h2>Needs attention</h2><article>")
        for row in attention:
            parts.append(f"<p>{escape(row['label'])} · {escape(row['stage'])}</p>")
        parts.append("</article>")
    parts.append("<h2>CI and coverage</h2>")
    if comparisons(data):
        trial = data["performance"]["evidence"]["ci_rollout"]
        hours = max(0, min(72, (trial["through"] - trial["start"]) / 3600))
        start = datetime.fromtimestamp(trial["start"], timezone.utc).strftime(
            "%b %d, %Y · %H:%M UTC"
        )
        parts.append(
            f"<p>Deployment {start} · 72h before · {hours:.1f}/72h after</p>"
            "<p>Line data includes partial reports available at review. Late reports are additional.</p>"
        )
    else:
        parts.append("<p>Waiting for rollout evidence.</p>")
    for r in comparisons(data):
        parts.append(
            f'<article><div class="title"><h3>{escape(r["repo"])}</h3>'
            f'<small>Verified fix rate · {escape(r["direction"])}</small></div>'
            '<div class="scroll"><table><thead><tr><th>Period</th>'
        )
        parts.extend(f"<th>{k}</th>" for k in LABELS)
        parts.append("</tr></thead><tbody>")
        for label, key in (("Before", "previous"), ("After", "current")):
            parts.append(f'<tr><th scope="row">{label}</th>')
            parts.extend(f"<td>{escape(x)}</td>" for x in summary(r[key]))
            parts.append("</tr>")
        parts.append("</tbody></table></div>")
        b = r["current"]
        if b["code"]:
            measured = b["covered"] + b["partial"] + b["late_full"] + b["late_partial"]
            parts.append(
                f'<p>After · {measured}/{b["code"]} code reviews with any line data</p>'
                f'<progress aria-label="Reviews with line data" value="{measured}" max="{b["code"]}"></progress>'
            )
        parts.append("</article>")
    parts.append(
        "<h2>Offline validation</h2><p>Mean absolute error for the review phase. Shadow proposals leave routing unchanged.</p>"
    )
    for repo, error, specialists, trial, cost in research(data):
        parts.append(
            f"<details open><summary>{escape(repo)}</summary><p>{escape(error)}</p>"
            f"<p>{escape(specialists)}</p><p>{escape(trial)}</p><p>{escape(cost)}</p></details>"
        )
    if not data.get("forecasts"):
        parts.append("<p>Waiting for a fresh validation report.</p>")
    parts.append("</main></html>")
    return "".join(parts)
