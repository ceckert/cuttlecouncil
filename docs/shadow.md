# Check the review planner

CuttleCouncil defaults to local rules. The old Gemini shadow sampler was retired. On a workstation configured with `"planner": "jev"`, TypeSafe System One scores structural features for live reviews. Local code uses those scores to set depth and roles, always including correctness. The router still chooses eligible providers.

~~~sh
cuttlecouncil classifier          # jev or off
cuttlecouncil classifier report   # saved decisions, fallbacks and thresholds
cuttlecouncil evaluate report 100 # recent delivery, timing, calls and graded outcomes
~~~

These commands read local records. The `plan` preview uses rules only and can differ from a live Jev review. When CI grace applies, the worker waits for the next eligible poll before requesting a classification. Missing credentials or a failed classification request lead to a rule-based plan.

## Privacy and control

Jev is a separate API request. The [adapter](../system_one.py) sends counts, language and risk categories, change flags and CI metrics. It omits repository names, paths, raw patches, findings and logs. The request can precede the review patch scan. Check [account boundaries](../SECURITY.md) before using it.

To return to local rules, pause discovery, let the active batch finish, run `cuttlecouncil classifier off` and verify with `cuttlecouncil classifier`. Resume only if previously running. This keeps history and provider settings intact. Older builds may report only the retired sampler state. Check the `planner` field in the report on those builds.

## Interpret the numbers

The classifier report counts saved decisions and reviews with findings. One job can make several attempts. A finding still needs independent verification. Use [graded outcomes](evaluation.md) to compare passes at each depth. A missing grade is unknown. Neither scoring nor benchmark promotion changes the planner automatically.

## Measure repeat reviews locally

Run `cuttlecouncil classifier shadow 100` to examine the last 100 Jev reviews with reviewer calls, ordered by job update time. Choose 1 to 999 reviews. The report excludes protected holdout families and can use an earlier baseline outside the sample. It checks local Git objects and may reconstruct and scan an eligible patch. Missing history or proof makes a review ineligible. No checkout, provider request or GitHub operation is needed.

For new Jev reviews, CC builds the anonymous Jev input for the change since the preceding revision locally. The shadow plan combines local rules for this delta with the existing whole-PR Jev risk scores on both revisions. It makes no additional Jev request. Each local job can record the baseline revision, aggregate delta size and depth, decision reason and candidate chunk numbers. Earlier reviews are reconstructed where possible. A changed policy, edited job or unavailable cache can limit replay.

CC keeps a full review in the simulation for high risk, unhealthy CI, removed assertions, changed bases, incomplete context or incompatible panels. It excludes files with prior findings, changed files and siblings in the same directories. A candidate requires the same fragment and caller hints, matching reviewer roles and depth, and a complete clean panel verified from original cache entries. No live reviewer, reuse rule, cache entry or receipt changes because of the proposal.

- `completion_seconds` measures actual elapsed phases on completed reviews. The reviewer call count also includes retries and incomplete work.
- `small_deltas` counts updates touching at most a quarter of the current file count after a completed review with the same merge base. Calls on those reviews measure workload only.
- `would_skip` counts fresh verified passes in completed full reviews covered by a proposal. `same_fragment_and_role` compares a simpler strategy that matches the fragment and role of a previously clean pass. Instructions, providers or surrounding code may differ. Model seconds can overlap. Observations are individual claims, including potential duplicates. Check confirmed claims and pass grades before drawing conclusions. Unknown grades cannot establish safety.
- `citation_repair` compares full retry bytes with a local window around every disputed added line. The second provider still gets the original scanned prompt. Compatibility measures whether that actual answer also satisfied the narrower location and evidence rules. No focused prompt is sent or saved. Older jobs have no byte measurements. A smaller prompt alone cannot establish accuracy or latency.

The report makes no changes to grades, subscriptions or routing. Any live use needs a separate decision.
