# Review performance and local grading

The macOS menu adds **Performance** and **Routing**. The same private supervisor snapshot drives `cuttlecouncil dashboard` and the Waybar tooltip. The performance scores and grading inbox use up to 100 recent terminal jobs from registered repositories. The Jev summary includes all saved decisions. Older versions can still show queue and quota state, even when learning data is missing.

## Understand a plan

In **Jobs**, look for the plan under a revision. The supervisor lists the reasons and requested roles from the configured planner. It reports measured line coverage separately from CI summaries. Missing coverage is unknown. A skipped role indicates a gap even if the delivery receipt was posted. With [Jev](shadow.md) selected, its scores can change the depth and roles.

## Read the scores

**Performance** counts completed and skipped passes on delivered reviews, including how many were reused from cache. It lists incomplete or interrupted jobs separately. The panel also shows median and p90 delivery times, graded findings, verified fixes and audited passes. Verified fixes count reproduced finding observations, including those submitted by [repair agents](feedback.md#automatic-repair-feedback). They contribute to precision. The [automatic audit](feedback.md#automatic-pass-audits) compares pass outcomes across two rolling weeks. Automatic grades appear under **Graded**. No operator action is required.

Each model and role has its own row. Precision uses explicitly graded findings. Recall uses audits with known defects. The ranges are descriptive 95% intervals. Repeated pushes can be correlated. A dash means the sample is missing. Cached answers never earn another independent grade. Earlier jobs may contribute completion counts while having no model attribution. The p90 measures the duration of a pass, not total PR turnaround.

The menu shows at most 24 rows, with the highest pass counts first. The Linux dashboard and tooltip summarize up to four. Use the CLI for deeper review.

## Optionally grade an outcome

1. In **Routing**, choose **Findings** or **Audits**. The menu keeps 12 cases per section. The row omits the reviewer identity, finding text and file path. A later reviewed push or a suggestion is a cue to inspect, never proof.
2. For a finding, **Copy inspect command** and run it in a private terminal. This reads the local cached claim only when its identity still matches. The command includes an opaque ID. Clipboards may sync. For a pass audit, copy its ID and locate it with `cuttlecouncil feedback list`. Compare with an independent known defect or a known-clean control. Leave insufficient evidence undecided.
3. Choose **Grade…**, verify the exact PR, revision and case, then **Save grade** or **Cancel**. If a grade changed elsewhere, refresh before retrying. Review saved decisions under **Graded**. A revision preserves the previous decision in local history.
4. Run `cuttlecouncil evaluate report 100` to see outcomes by Jev depth. The menu’s finding counts alone cannot establish accuracy.

On Linux, use `cuttlecouncil feedback list`, then `cuttlecouncil feedback inspect ID` for a finding. Confirm an owner grade with `cuttlecouncil feedback grade ID LABEL REVISION confirm`, using the full ID and current numeric revision from the list. For a finding, labels are `confirmed`, `incorrect`, `deferred` (valid but deferred), `duplicate`, or `unknown`. For an audit, choose `caught`, `missed`, `clean`, `false-alert`, or `unknown`.

Grading writes only the local feedback ledger. It does not post, request a review, change a hold or modify production routing. The shared dashboard and Waybar tooltip omit individual grades, claim text and local case IDs. Existing job labels and links still identify your repositories and PRs.
