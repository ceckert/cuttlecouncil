# Partial-review reuse design note

## Problem

Across ~700 historical local job records, `jobs with reuse` was **0** during a window where `codex` and `claude` were at reserve and `agy` was the only ready provider. Every `high`-risk PR completed as a `Partial review` (e.g., `1/3` passes completed, `regression` and `resilience` skipped).

Because `followup.reusable_baseline` rejects any prior job with `prior["skipped"]`, partial reviews can never seed follow-up reuse — even when the mandatory `correctness` pass was complete, clean, and `evidence_checked`.

## Proposed opt-in invariant (future implementation)

Keep the existing default strict (`reusable_baseline` continues rejecting `prior["skipped"]`). If per-role reuse is added later behind an explicit opt-in flag:

1. **Per-role exact match only.** A clean cached `correctness` pass may be reused only for the `correctness` seat on an unchanged chunk whose exact `routing.prompt_digest`, `policy`, `focus`, and `context_signature` match and whose `evidence_checked is True`, `findings == []`, and 64-hex `attempt_id` all verify.
2. **Never upgrade a partial review to complete.** Skipped roles from the prior review remain explicitly skipped (or run fresh if their providers recover). The follow-up receipt must still disclose `Partial review` with exact completed/total pass counts whenever any role is skipped.
3. **Never reuse across file changes or prior findings.** Any path changed between `old..new` or holding a prior finding remains strictly excluded.
4. **Separate benchmark first.** Replay historical partial-review follow-up pairs locally (aggregate counts only) before enabling any opt-in flag.
