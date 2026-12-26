# Evaluate reviewers locally

Run `cuttlecouncil evaluate report 100` for the 100 most recently updated delivered, incomplete or interrupted jobs. Omit the count for all history. The report reads local job records, owner decisions and [verified reproductions](feedback.md). It makes no provider calls, posts nothing and leaves routing unchanged.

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
