# Review performance on the workstation

Run `cuttlecouncil dashboard` for a fresh view of local state. Waybar shows the same information in its tooltip. On macOS use **Jobs** for active work and **Performance → Across repositories** to switch between Speed, Coverage and Validation. The original per-repository evidence ledger follows the overview.

## Reading the queue

Running jobs appear first. The terminal shows at least five active rows and the number of additional jobs. Use `cuttlecouncil snapshot` for all rows. A position marked with a tilde is a projection using the most recent poll, current priorities and a new admission cycle. Jobs in cooldown or awaiting verification have no position. New heads, changing priorities, pauses, quota and work already admitted can all change the order.

Estimated duration covers the entire review phase including preparation. The running clock shows elapsed phase time. Queue delay, CI grace and publication time are separate. The displayed mean absolute error is from historical forecasts on that repository. It is not a guarantee. Only eligible full reviews get estimates, after planning and when validation supports them. Missing or stale forecast data leaves the queue available.

## Private browser view

On macOS or Linux, create a new private report in a terminal using a restrictive file mode.

~~~sh
(umask 077
 report=$(mktemp -d) || exit 1
 cuttlecouncil dashboard html > "$report/reviews.html" && printf '%s\n' "$report/reviews.html")
~~~

Open the printed file in a browser. This snapshot works offline with no scripts, listener, API access or external assets. Generate a new file to refresh. Keep reports private and remove them when done. They include repository names, active PR numbers, status and aggregate measurements. They omit finding text, review links, credentials and quota data.

## Comparing results

The CI comparison keeps the existing deployment timestamp. The first 72 hours after that rollout are compared with the preceding 72 hours. Another 24 hours allow time for proof of repair. This window measures the CI rollout, not a later dashboard upgrade. Different workloads can affect speed.

Line data measures how often a code review had a full or partial report. Late reports count separately and never change the original review input. A dash means no denominator or no measurement. In Validation, compare mean absolute error and p90 error for duration forecasts. The specialist comparison uses separate paired reviews. Observed repairs per call and minute depend on which repairs have proof. Shadow results never change review assignment.
