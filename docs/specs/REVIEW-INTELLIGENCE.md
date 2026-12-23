# CuttleCouncil • Accuracy-first review routing

Architecture target for the single-user Mac and Linux service. See [delivery contracts](DELIVERY.md) and [decision boundaries](DECISIONS.md) for the first release.

## Decision

Use one optional, bounded decision per eligible PR revision to identify what must be checked. Choose the actual reviewers locally using evidence about their performance, the time left in each quota window and who is free. Run the classifier in shadow mode first. Keep the existing CLI, timer, dashboard and GitHub receipt. GitHub continues to run tests.


## 1. Collect enough context to make a real decision

1. Preserve eligibility, CI grace and exact head checks. Compute the existing rule-based plan first. Run the existing file, patch and prompt checks **before** sending anything to the classifier. Never send a held revision to a model, including for triage. Revalidate a changed base or head.
2. Build a local index per immutable Git tree. Use static parsers, manifest relationships, caller references and test imports. Never execute a PR's build, hooks, dependency installation, tests or indexing plugins on the signed-in host. Read committed blobs, never a developer's working files. Apply the same path, size, content and disclosure checks to every additional blob. Withhold unapproved context.
3. Group changes by behavior. Example: one worker, the database update it calls, its rollback path, and the matching retry test. Map every changed hunk to at least one group. Unsupported languages, dynamic dispatch and incomplete indexes mean unknown context. Fall back to the full patch and mark gaps. Still split oversized groups with the existing safe chunker.
4. For each group, record numeric churn, branch changes, affected interfaces, state transitions, test edits, prior verified defect categories and CI results. Bind coverage to repository, trusted workflow, run, head and test suite. Parse bounded data such as LCOV or coverage XML without executing artifacts. Associate changed executable lines and relevant branch outcomes with the exact head. Missing or stale coverage is unknown. A passing suite cannot establish that a specific failure path was exercised.
5. Retrieve a bounded selection of relevant signatures, callers, assertions, and before/after snippets if disclosure is allowed. Do not send arbitrary whole trees, CI logs, review conversations, issue instructions or credentials. Give every item a local reference. Treat repository text as untrusted data. Keep grader labels, future fixes and other reviewers' conclusions out of independent review prompts.

## 2. Use Gemini as a typed classifier

Start with gemini-helium-low, available on this workstation. Compare it with the existing rules on paired examples. Compare another low-effort candidate only if the first is too slow or misses important classes. The classifier does not need a product-specific model endpoint. Use the same approved CLI adapters and family reservation as review workers. Extra classification competes for quota and can occupy a review slot.

Skip classification for safely recognized trivial edits, held content, stale heads, no spare capacity and unchanged relevant facts. Bound the entire call, including queue time. A provisional 15-second maximum is a hypothesis to test against actual startup time. When safe, overlap it with CI grace. If final CI changes, re-evaluate locally and never weaken a plan based on a stale answer. Late, malformed, conflicting and low-evidence answers select the conservative fallback. Never block required reviews on a classifier. Cache by repository, base and head, context and CI fingerprints, classifier version and rubric. No retries for this optional call.

### Example of a production response

~~~json
{
  "groups": [{
    "group": "g1",
    "risks": ["concurrency", "persistent_state"],
    "test_evidence": "partial",
    "uncovered_behaviors": ["duplicate_delivery", "rollback"],
    "roles": ["correctness", "resilience", "regression"],
    "depth": "high",
    "evidence": ["d2", "caller1", "test4"],
    "abstain": false
  }]
}
~~~

The host creates the group and evidence IDs. Risk, role, depth, test evidence and uncovered behavior fields are controlled enums with an unknown option. Require exactly one response per input group, bounded arrays and no extra keys. Evidence must belong to that group. Forbid executable text, file selectors, provider names, approval actions and billing choices. Validate evidence locally. The classifier may request more attention but cannot claim measured coverage or lower a hard policy floor. Calibrate any numerical probability on held-out cases before relying on it. Treat self-reported confidence as a feature at most.

### Rules for enforcement

- Start with the union of current required review scope and the proposed additions. During shadow mode the production plan is untouched. After validation allow the router to specialize only discretionary work.
- Mandatory correctness gets the first provider reservation per change group. Training and optional tasks may never claim the last eligible slot ahead of it. Independent reviewers must come from distinct eligible families for the same group. Mandatory passes queue when capacity is missing. Optional gaps remain visible.
- Authorization boundaries, irreversible migrations, money movement and multi-actor state transitions require explicit checks of the relevant failure path. Enforce the minimum independent coverage in local versioned policy. A model cannot remove it. No coverage inference from green CI alone.
- E.g. a five-chunk PR with a single sensitive worker might merit five correctness passes, one resilience pass covering the worker and its write, and one regression pass covering the failure test. This is a hypothetical seven-pass alternative to fifteen. It is only valid if all risks fit those contexts, independent checks are satisfied and held-out evaluation supports the change. Never truncate to meet a call target.
- Preserve evidence validation, finding publication and receipt rules. Keep “review delivered”, “every planned role completed” and “defect confirmed” separate. Any new merge rule is a separate product decision.

## 3. Keep original evidence and grade it

Extend the existing job records with local event IDs. Use SQLite for a private, rebuildable index and transactions if needed. Do not put raw diffs, private comments or account data into the learning store.

| Record | Minimum fields |
|---|---|
| Decision | PR lineage, base/head, behavior group, risk tags, rule plan, classifier prediction, features, policy version, chosen plan, eligible alternatives, selection reason |
| Pass | Decision, role, exact resolved model and provider, effort, prompt/context hashes, chunk, original attempt ID, cache parent, duration, timeout, outcome, skipped reason |
| Observation | Pass, normalized defect ID, evidence IDs, severity, verification status, duplicate cluster, published thread ID |
| Judgment | Defect ID, label, source, reviewer, evidence reference, timestamp, confidence tier, superseded judgment ID |
| Audit | Frozen case, expected defect and affected scope, clean control, model exposure to sufficient context, whether detected, independent adjudication |

Capture observations before supervisor.py merges by path and line. Distinct bugs can share a line. One bug can appear at several anchors. Preserve independent credit for every detector while counting a defect once in the public result. Reused cache entries do not create fresh trials. Never attribute a merged finding to every member of the panel. Backfill operational history only unless a unique source observation can be reconstructed.

The private menu gains a **Grade** action with Confirmed, Incorrect, Duplicate, Valid but deferred and Unsure. A repair agent can submit a proposed label with a test or fix reference. Strongest evidence is a relevant reproducer failing on the reviewed head and passing with the isolated fix, or explicit human adjudication. Test execution stays in trusted CI or an isolated, credential-free runner. Thread resolution, code churn, approval, thumbs-up, silence and merge status are weak signals. Unknown stays unknown. Never accept untrusted comments as training instructions.

Audit clean reviews as well as findings. Match later verified regressions back to the original exposed change, sample negative cases, and use hidden synthetic defects on known-good code. An independent reviewer can triage disagreements without seeing model identities. Its vote alone cannot become ground truth. Charge a miss to a model only when it had the relevant duty, information and opportunity. Separately track system misses from omitted scope, bad retrieval, unavailable providers or wrong routing.

## 4. Select a panel and improve it

For each risk class, role and language family, estimate confirmed precision, audited recall by severity, false alerts on clean cases, and the chance of completing with valid evidence. Pool sparse observations toward broader model/role estimates. Keep model versions, context changes and prompt versions visible. Track unknown-label rate, timeouts, verification failures and latency separately. A slow correct model and a fast inaccurate model need different interventions.

Enumerate feasible assignments for up to three families. Use paired results for a second reviewer's **additional** confirmed catches on the same examples. Do not assume independent errors. Enforce policy, disclosure and quota first. Prefer plans with the lowest conservative estimate of missed serious defects, then better precision and fewer false alarms. When accuracy is indistinguishable within a predeclared tolerance, choose faster p90 end-to-end time to the first verified finding and complete receipt. Consider measured subscription usage last. Include failed calls and queueing. A timeout counts against delivery reliability, never as a clean review.

The classifier identifies the task. A versioned local table chooses the assignment. Keep the two separate so new evidence can improve routing without rewriting the classifier. Start with existing preferences and broad estimates. Never learn from number of comments alone.

### Evaluation and release

1. Instrument without changing behavior. Add deterministic tests for mandatory-first admission with one eligible provider and competing optional roles, stale jobs, holds, deduplication and cache attribution.
2. Freeze a benchmark from independently verified past defects and clean controls. Group all pushes, stacked PRs and related fixes together. Split by lineage and time. Keep a final test set out of training and tuning. Reconstruct context as of the original review. Historical replay alone cannot evaluate reviewers who never received that work.
3. Shadow a small opt-in sample on spare subscription capacity. Randomize additional reviewers on matched cases to reduce selection bias. Never withhold mandatory coverage. Bound calls and stop on backlog, stale usage, cooldown or near-reserve. Keep experimental output local. No duplicate public reviews. Compare the rules-only plan, semantic classification alone and classification plus learned assignment.
4. Inspect paired results by severity and task class. Report uncertainty clustered by PR family. A new critical miss blocks promotion. Predefine acceptable precision and recall margins, require enough independent evidence, and retain the baseline if uncertainty is too wide. A fast but incomplete receipt is not a speed win. Guard against lower audit coverage.
5. Recompute a candidate table locally each week. Show the evidence, proposed change and rollback in the app. Start with owner promotion. After validation, allow automatic promotion only for bounded model preference changes that pass fixed gates. Never auto-change disclosure, quota, critical scope, publishing, or merge policy. Detect changes to model aliases and fall back to broad estimates while a new version is evaluated.

## 5. Delivery sequence for this repository

1. **Attribution and scheduling** in supervisor.py and routing.py. Retain pre-merge observations, model and cache lineage. Fix mandatory-first admission and measure queue time.
2. **Context and evidence** in planner.py and followup.py. Add versioned context and trusted coverage adapters. Begin with Go and Terraform plus their relevant tests. Keep unsupported languages on the existing path.
3. **Classifier shadow trial** through review.py with a distinct response schema, short deadline, isolated prompt, exact source policy, family lock and eligibility checks. Add a replay command and a comparison view.
4. **Adjudication and reporting** in dashboard.py, the CLI, the macOS menu and the shared Linux snapshot. Show why each role ran, which were skipped, confidence and sample size, fresh versus cached work, and a weekly exception inbox.
5. **Policy promotion** after validation. Include a local disable switch and one-step rollback to the old route. Require shadow evaluations and synthetic offline fixtures in CI. Never put real user histories into the public repository.

## Billing and account boundaries

Use signed-in, unmodified first-party CLIs on the owner's machine. No OAuth token extraction, shared relay, API-key fallback, hosted review trigger or unattended credit purchase. Paid overages and automatic refill must be disabled where applicable. A reserve is a threshold, not a cap. Enforce the existing 3% reserve, forecast the next call's use of the most constrained window, and reserve actual capacity for mandatory work. If the funding path is uncertain, skip optional inference and defer any call requiring an unverified paid fallback. A provider can process source remotely even when its client runs locally.
