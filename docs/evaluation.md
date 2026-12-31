# Evaluate reviewers locally

Run `cuttlecouncil evaluate report 100` for the 100 most recently updated delivered, incomplete or interrupted jobs. Omit the count for all history. The report reads local job records, owner decisions, [derived pass audits](feedback.md#automatic-pass-audits) and verified reproductions. It makes no provider calls, posts nothing and leaves routing unchanged.

Run `cuttlecouncil evaluate forecasts` for [local duration backtests, measured specialist contribution and shadow panel costs](forecasts.md).

## Compare review runs

| Field | Interpretation |
| --- | --- |
| `delivered`, `partial`, `failures` | Partial reviews are a subset of deliveries. Inspect `skipped_by_role` for missing passes. |
| `timing` | Each recorded phase reports a sample count, median and p90 in seconds for delivered jobs. Total runs from queue entry through local completion or publication. Concurrent model time overlaps review time and is excluded from the total. |
| `ci_grace` | Of the jobs that waited for CI, how many had a failure or patch coverage in their saved plan? Later retries can update the plan. |
| `calls` | Recorded reviewer CLI attempts, including retries and failovers, and separate Jev requests. Cache hits add no calls. Check `jobs` for the number of instrumented jobs. Older histories without counters show null. Counts cannot establish token usage or charges. |
| `verified_fixes` | Confirmed findings with current reproduction evidence. Two observations about one defect may have separate proofs. Owner corrections supersede them. |
| `jev_outcomes` | Distinct uncached passes by planned depth, with finding labels and known audit outcomes. Unknown counts ungraded or withdrawn findings. Multiple observations can refer to one bug. |

Compare similar PR sizes and risk levels. Check a sample of unflagged changes as well as reported findings. Grading only successfully reproduced bugs biases precision upward. Keep separate clean controls for false alarms and independent known defects for misses.

## Read the model rows

- **Precision** counts confirmed and valid but deferred findings divided by those plus incorrect findings. Severity rows use that same definition. Duplicates and unknowns stay outside the denominator. Suggestions do not count as decisions.
- **Recall** uses independently audited passes marked caught or missed. A clean receipt does not imply that the reviewer caught everything. Clean and false-alert audits produce a separate false-alert rate.
- **Uncertainty** is a descriptive 95% Wilson interval. Missing denominators produce null. Sampling and repeated pushes can bias these numbers. Unique catches require paired evidence, so unpaired rows have null unique counts.
- **Delivery** counts completed and skipped passes on delivered jobs, including cache hits. Interrupted or incomplete jobs are counted separately. Model rows use distinct, uncached attempts only. Their p90 is original model-call duration in seconds, excluding queue time and failed calls. Missing model data stays unknown.

## Prepare a frozen comparison

1. Use `cuttlecouncil evaluate seeds` to export owner-audited baseline outcomes. Keep the JSON private, outside any checkout. The family hash initially groups all heads for the same repository and PR. Assign the same family to related PRs, backports and stacks. A pass ID identifies a local audit. Never duplicate cases to inflate the sample.
2. Assign severity independently, including a consistent level such as P3 for clean controls. The export deliberately leaves severity null and cannot pass replay validation until reviewed. Use one adjudicated defect or clean control per case. Check that each model received equivalent evidence and the same role. Leave out ambiguous exposure.
3. Collect comparison outcomes on the frozen revision with neither later fixes, review comments, expected labels nor other answers visible. Adjudicate against the same case. On positive cases, an alert means the reviewer found that specific defect. On clean controls, an alert means a false alarm. Use null for an abstention, failed response or missing reviewer. Use the resolved model version. Freeze the candidate roster, family groups and cutoff before examining the test results. This command evaluates recorded decisions only.
4. Save a JSON array of cases like this invented example. Use positive integer Unix seconds for time. Case, family and model tokens accept ASCII letters, digits, period, colon, hyphen and underscore up to 96 characters.

~~~json
[
  {
    "id": "audit-1",
    "family": "stack-1",
    "time": 1700000000,
    "role": "correctness",
    "severity": "P1",
    "truth": true,
    "baseline_model": "incumbent-v1",
    "results": [
      {"model": "incumbent-v1", "alert": false, "seconds": 14},
      {"model": "alternative-v2", "alert": true, "seconds": 21}
    ]
  }
]
~~~

Run `cuttlecouncil evaluate replay cases.json 1710000000`. Only local regular files up to 8 MB are accepted. The example alone is intentionally insufficient. For a runnable comparison, use the synthetic examples in [test_evaluation.py](../test_evaluation.py). No GitHub, CLI login or subscription is necessary for replay.

## How the recommendation works

The supervisor excludes families spanning the cutoff entirely. Cases strictly before the cutoff train each role separately. Require one incumbent and at least five distinct families each for known defects and clean controls. Only models that responded to every training case can compete. Minimize families with misses, P0 first through P3, then families with false alarms, then p90 latency. An exact tie favors the incumbent. This threshold limits noisy suggestions. It is not a production activation criterion.

For each suggested alternative, compare it with the incumbent on the same held-out cases at or after the cutoff. Inspect additional and lost catches, false alerts, severity-specific miss counts, family counts and how often every known positive in a family was found. Use status, sample sizes and the family-level Wilson interval together. Abstentions and missing results are reported separately. They invalidate the strict paired evidence used by downstream comparison gates. A role with no stronger eligible alternative remains on the existing preference. No report or replay modifies the live review policy.

## Blind family audits

After a successful poll, the local service draws from newly delivered PRs with a verified original pass. A family is one registered repository and PR number. Earlier families stay out even on a new head. A private random salt assigns about 30% to discovery and 30% to a permanent holdout. The rest stay out of the queue. A uniformly chosen pass on the first eligible head fixes the scope, including silent passes. Later pushes cannot add votes. The cross-chunk draw remains separate. Holdout families are excluded from new ordinary samples and seed exports. Keep all case material private and never use the holdout to tune prompts. Local administrators can still inspect source records.

Use a private terminal. Keep the blind examiner separate from anyone who has seen review results. The owner must confirm both steps. The family ledger is separate from feedback grades and has no command to replace a locked decision.

1. Run `cuttlecouncil evaluate families queue` and select a blind ID. Reconstruct its exact patch, chunk and context. Independently test the scoped contract. Leave uncertain cases pending. Save each distinct defect description and reproducer privately, or a single scoped clean check. Hash each record with SHA-256.
2. Run `cuttlecouncil evaluate families lock ID positive HASH1,HASH2 confirm` or `cuttlecouncil evaluate families lock ID clean HASH confirm`. Use lowercase hex and one hash per distinct target. The ledger stores commitments only.
3. Run `cuttlecouncil evaluate families reveal ID`. Compare each target with the original pass and the final report. Shared lines alone are insufficient. For example, `cuttlecouncil evaluate families match ID 1,absent 2,1 confirm` records one target caught by the pass and both found in the report. Use one-based indices in commitment order. A claim earns credit once. For a clean control use `clean` or `false-alert` for each side, considering only the audited scope.
4. Run `cuttlecouncil evaluate families` for separate cohorts or `cuttlecouncil evaluate families benchmark N` for the fixed first N holdout families and their fingerprint. Predeclare N before viewing results. Retain the ledger, original jobs, cache and private checks. Missing or changed evidence keeps cases pending and suppresses rates.

The primary yield is distinct independently verified targets represented in posted reports per 100 sampled PRs. Local-only findings earn no communication credit. One pass defines the audited scope, so this is a lower bound within that sample. Recall counts positive families with **all** targets found in the final report. The false-alert rate uses scoped clean families. Both show descriptive Wilson 95% bounds. Require at least 60 positive and 60 clean families plus complete adjudication before considering a change. This evidence check never promotes a policy. Seconds and optional USD costs cover sampled passes only.

### Automatic controls

The worker checks the frozen holdout draw on each poll. The menu's Routing → Sample view and `cuttlecouncil evaluate automatic` show the latest totals. `cuttlecouncil evaluate families` also rechecks the original answer and report against the cached contracts under `holdout.automatic`. This requires no grades, provider calls or execution of PR code.

A control requires a complete, single-chunk full review of a supported change. It checks either a JSON revision pin against the Git submodule it tracked at the base, or strict JSON syntax in a single modified package.json or package-lock.json with a valid base. The worker reads immutable local Git objects, checks at most twelve new candidates per refresh with a one-second admission budget, and retries missing objects after an hour. Initial coverage accumulates over several polls. The cache stores fingerprints and results only.

A clean control says nothing about other behavior. Silence counts only against the checked contract. A claim needs an exact assertion and path. Unrelated, ambiguous, unavailable and manually locked cases remain unscored here. Separate repair counts measure verified catches by the sampled pass and silent passes where a peer saw the same input and found a subsequently verified issue. These selected observations may overlap the independent checks. Neither measure changes manual commitments, population rates, training data or routing.

Run `cuttlecouncil evaluate families backtest` to compare later failing-before and passing-after repairs to the original report. Counts refer to observations, which can repeat a defect. An older report can establish an exact detail and location match. Ambiguous same-line collisions and unavailable evidence stay separate. This selected set cannot establish recall.

## Defect identity

Each new job stores a private defect record for each report entry. It links original observations, evidence references, locations and the grouping decision. At one location the trigger, requirement, mechanism and consequence must agree exactly to combine different fix suggestions. Unstructured text requires exact agreement. Ambiguous endpoints disable caller grouping. Separate same-line defects share at most one inline thread and the others appear in the receipt. The prompt version changed, so old answers cannot substitute for new reviews.
