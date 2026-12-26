# Comparing review policies locally

The offline benchmark is separate from the [live planner](shadow.md). Promotion changes the model used as a baseline in subsequent local benchmark evaluations. It cannot affect a reviewer selection, planner, disclosure rule, quota, job, receipt or GitHub check.

## Compare similar work

Run `cuttlecouncil policy cohorts` to see reviewer scores by language, risk, actual model and role. Check independent PR counts and confidence intervals alongside the number of revisions. Language and risk are revision-level descriptors. Changes spanning several categories are marked mixed. Do not infer performance on one file from a whole-PR outcome. Missing evidence produces unknown metrics.

## Weekly owner review

1. Inspect `cuttlecouncil classifier report` and `cuttlecouncil policy evidence`. The latter uses historical Gemini shadow records only. It joins saved predictions to the same completed revision and local grades. It counts confirmed observations whose role the classifier omitted from **every** group. Review these cases before interpreting speed gains. A role present in one group does not prove it covered every group. Audited misses and repeated pushes need separate investigation. These associations alone cannot authorize promotion.
2. Use [private grades](feedback.md) and [frozen paired cases](evaluation.md). Hold out independent families and recent negative controls. Do not use future fixes as reviewer input. Preserve the benchmark file privately. Keep a final test set separate from tuning. Replay never asks another provider to review code.
3. Run `cuttlecouncil policy evaluate cases.json CUTOFF` with positive Unix seconds. This saves a versioned candidate, evidence fingerprint, rule version, evaluation time and gates locally. It never stores the cases themselves. Check reasons, model versions, sample sizes, lost and additional catches and p90 latency. A missing or abstaining model in a required comparison blocks the evaluation.
4. For an eligible comparison only, run `cuttlecouncil policy promote ID REVISION confirm` with the returned ID and baseline revision. Confirm `cuttlecouncil policy status`. Future evaluations use the promoted model for each selected role. Inspect `cuttlecouncil policy history` for the local audit trail. Restore the previous benchmark with `cuttlecouncil policy rollback REVISION confirm` using the current revision. A rollback invalidates outstanding candidates.

## Initial gate

Each proposed role needs at least 60 distinct held-out families containing defects and 60 containing clean examples. One family may contribute to both sets. It must have recent holdout evidence within 30 days. Reject any additional miss (especially P0/P1) or newly introduced false alert on a previously correct case. Require a correctness gain or a lower p90 on equivalent outcomes. Fewer independent examples or a speedup obtained at the cost of accuracy keep the baseline. Versions expire for promotion after seven days. Changes to the comparison revision or gate version require evaluation again.

These thresholds are conservative engineering choices for an offline experiment, not a statistical guarantee. Confirm the case provenance, model identities, timing method and representative sample mix independently. Treat a changed model alias as a new model. The owner controls the local ledger. Automatic promotion and live learned routing require separate future review.
