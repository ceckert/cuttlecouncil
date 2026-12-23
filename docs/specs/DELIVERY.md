# Review intelligence delivery log

[Parent #38](https://github.com/ceckert/cuttlecouncil/issues/38) is the live tracking log. Each heading links to the authoritative issue, branch handoff, tests and PR. GitHub tracks closures. Keep one PR per phase. Ready means prerequisites have landed. Blocked work may be prototyped against these contracts in isolated branches.

[Architecture](REVIEW-INTELLIGENCE.md) · [Decisions](DECISIONS.md) · [Octogee worker instructions](../../AGENTS.md)

## Phase 1

[Implementation PR #47](https://github.com/ceckert/cuttlecouncil/pull/47)

[#39 — Preserve finding attribution and admit correctness first](https://github.com/ceckert/cuttlecouncil/issues/39) · area/routing

Retain each independent observation before merging findings and reserve a provider for mandatory correctness before optional work.

Dependencies — None

- Test one-provider and concurrent scheduling without serializing independent reviewers.
- Record model, role, chunk, evidence reference, cache lineage and stable observation IDs. No duplicate credit on replay.
- Keep posting, validation and 3% reserve behavior intact.

## Phase 2

[Implementation PR #50](https://github.com/ceckert/cuttlecouncil/pull/50)

[#40 — Build committed context and collect trusted test coverage](https://github.com/ceckert/cuttlecouncil/issues/40) · area/context

Build a bounded local view of changed behavior, callers and tests for Go, TypeScript and Terraform. Associate coverage with trusted CI evidence.

Dependencies — None

- Read committed objects only. Track unsupported and incomplete context as unknown.
- Accept bounded coverage only with trusted provenance and matching head. Test stale and malformed inputs.
- Keep GitHub tests in CI and keep new context local.

## Phase 3

[Implementation PR #49](https://github.com/ceckert/cuttlecouncil/pull/49)

[#41 — Classify review needs with Gemini in shadow mode](https://github.com/ceckert/cuttlecouncil/issues/41) · area/routing

Compare the current plan with a typed Gemini Helium Low prediction using the official signed-in AGY CLI.

Dependencies — #40

- Only opt-in shadow mode. Skip holds, stale jobs, busy capacity and unsafe quota states.
- Bounded schema, timer, family lock, local-only results, no API fallback or new source disclosure.
- Test malformed, abstaining and late responses. Production scheduling and receipts remain independent.

## Phase 4

[Implementation PR #48](https://github.com/ceckert/cuttlecouncil/pull/48)

[#42 — Collect verified feedback and grade individual findings](https://github.com/ceckert/cuttlecouncil/issues/42) · area/learning

Create a local judgment ledger and CLI for labels, evidence and superseding corrections. Import weak feedback as proposals only.

Dependencies — #39

- Stable lineage, explicit unknowns, duplicate handling and no double counting.
- Support verified reproduction or human grades, suggested feedback and clean-case audits.
- No arbitrary comment author can change a trusted grade.

## Phase 5

[Implementation PR #52](https://github.com/ceckert/cuttlecouncil/pull/52)

[#43 — Replay independent cases and compare reviewer assignments](https://github.com/ceckert/cuttlecouncil/issues/43) · area/learning

Build a local historical benchmark and recommend model assignments with accuracy ahead of speed.

Dependencies — #39, #42

- Separate PR families and time splits. Include clean controls, misses and abstentions.
- Report model, role, severity, uncertainty, marginal catches, latency and completion separately.
- Use cold-start fallback and recommend only. Never alter production selections.

## Phase 6

[Implementation PR #53](https://github.com/ceckert/cuttlecouncil/pull/53)

[#44 — Show Performance, Learning and decision details in the menu](https://github.com/ceckert/cuttlecouncil/issues/44) · area/dashboard

Explain review coverage and expose scorecards and a grading workflow on macOS with shared CLI and Linux status.

Dependencies — #42, #43

- Add Performance and Learning next to Overview and Jobs. Support older snapshots.
- Surface sample sizes, unavailable evidence, skips and review reasoning without private content.
- Require explicit actions for judgments and keep usage local.

## Phase 7

[#45 — Version candidate policies with evaluation gates and rollback](https://github.com/ceckert/cuttlecouncil/issues/45) · area/routing

Evaluate, version and roll back local policy candidates. Keep the production route fixed throughout this milestone.

Dependencies — #41, #43, #44

- Reject insufficient evidence, critical misses, stale or regressed candidates. Preserve audit history.
- Allow explicit promotion and rollback of the comparison baseline only. No live activation.
- Test install, update, fallback and rollback on synthetic data. Verify classifier shadow-only after deployment.

## Verification and continuation

- [Specs PR #46](https://github.com/ceckert/cuttlecouncil/pull/46) established the contracts before integration. Follow the linked PRs and [epic timeline](https://github.com/ceckert/cuttlecouncil/issues/38) for CI, commits, phase 7 integration and deployment evidence.
- The first five phases passed 215 tests in a combined worktree. With the menu, updater and policy gate, the local integration suite passed 227 tests. The paired Swift app built and verified. Use the PR checks for the exact final counts on each platform.
- In a new Octogee session, follow [AGENTS.md](../../AGENTS.md). For a follow-up, create a feature issue with area, priority, dependencies, summary, motivation, acceptance criteria and no private data. Link it to the relevant phase. After merging, record the tested head and squash commit in its issue.
- Never enable live learned routing by completing this checklist. Review [policy evidence](../policy.md) first. Any future production change needs its own proposal, representative held-out benchmark, safety review and explicit owner decision.
