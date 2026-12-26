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
