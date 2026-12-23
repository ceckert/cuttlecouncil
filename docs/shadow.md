# Compare Gemini with the review planner

CuttleCouncil can ask the signed-in Antigravity CLI for a second opinion **after** the regular review finishes. The result stays local. It cannot select a reviewer, change a role, delay publication of that review, release held content or create another receipt.

## Opt in on one workstation

Use a registered Gemini reviewer with supported [headless mode](https://antigravity.google/docs/cli/headless/). Check that `agy models` offers `gemini-helium-low` and confirm that paid overages and automatic credit purchases are disabled for the account. Read the [account and disclosure boundaries](../SECURITY.md) first. This option applies to eligible reviews in **all** configured repositories.

~~~sh
cuttlecouncil classifier          # default off
cuttlecouncil classifier shadow   # allow optional calls on subsequent idle polls
cuttlecouncil classifier report   # aggregate saved comparisons, no model call
cuttlecouncil classifier off      # stop future samples
~~~

There is no live mode. A timed-out or malformed response consumes the attempt. Turning sampling off leaves local history intact. A call already started may still finish.

## Limits and eligibility

- The supervisor checks only after a successful discovery with no review work. Pending publication, retry requests, waiting jobs, a pause or a busy provider prevent admission. A review must have passed the normal review checks, finished after opt-in and be less than an hour old. Held or specially approved revisions, low-effort work and unknown context are skipped.
- Only one attempt per revision, at most one sample every 15 minutes across the installation. The timer selects the newest eligible revision. A preflight can skip an attempt without consuming it. The experiment uses the supervisor and provider locks. A 15-second budget covers checks and inference.
- Both Gemini windows must be available and above the configured reserve or 3%, whichever is higher, plus two percentage points. This extra margin does not guarantee a specific cost. Active AGY cooldowns stop sampling. The adapter uses the same restricted environment, sign-in verification and no-credit session settings as Gemini reviews. It never retries with another model or an API key.
- The supervisor rechecks open, same-repository, non-draft author eligibility, head and base before and after the call. A changed revision or configuration invalidates the result. The classifier cannot alter a production cooldown.

## Data and interpretation

Only allowlisted language and risk categories, anonymous group numbers, structural counts, coverage percentages where known, and CI counts go into the scanned prompt. It contains no repository identifiers, paths, PR text, patches, findings, credentials or raw logs. The classifier receives the evidence available at review time. A response must use exactly the supplied groups, cite known fields, include correctness and preserve unknown test coverage. Partial counts are lower bounds.

The supervisor stores one private comparison in `~/.local/share/pr-supervisor/shadow/<job-id>.json`. It includes revision identities, fingerprint, rule-based depth and roles, duration, and the validated typed prediction when available. No free-form answer or provider error is retained. Attempt counts include these samples. A record left at `started` after interruption is never automatically retried.

The report compares each group's depth and role set to the original whole-PR plan. A difference in any group counts once per revision. Abstentions, timeouts, rejected and stale replies are excluded from that comparison. **Disagreement does not establish accuracy.** Compare independent, graded outcomes across PR families before considering any policy change.
