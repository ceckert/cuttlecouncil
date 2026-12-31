# From a push to an inline review

1. A user timer runs `tick`. An exclusive file lock keeps timer batches on this machine from overlapping. `gh pr list` reads up to 200 open PRs per repository authored by the current login. Drafts and cross-repository heads are excluded.
2. Each new repository, PR number and head SHA gets a local job. A changed head supersedes queued work. A base-only update does not trigger a fresh review. Git fetches missing commit objects and computes the merge base without checking out a branch.
3. The planner reads line counts, paths, zero-context changes and check runs for that head. The review patch includes five context lines. No CI logs, PR bodies or review comments enter the prompt.
4. The router reads official CLI quota signals and picks an eligible provider for each role. Each invocation receives a numbered patch and role-specific instructions. A worker handles one PR revision at a time. A lone revision can use spare capacity to run roles in parallel within a chunk. Other reviewers never see a prior model’s answer.
5. The publisher accepts structured findings on added lines. With posting enabled it rechecks the PR and submits a GitHub `COMMENT` review. Clean reviews only publish when receipts are explicitly enabled.

### During long reviews

During a batch, a background thread polls GitHub at 45-second intervals. The macOS and Linux user timers use the same interval between runs. It updates the last poll time and queues new heads without changing existing jobs. A new revision can therefore appear as `queued` in `result` while another review is running. The scheduler retires obsolete queued work on each healthy poll, leaving active files to their workers. Due publication comes first. After ten minutes, waiting jobs join confirmed retries in arrival order ahead of ordinary work. Otherwise GitHub merge readiness, changed lines and file count determine priority. These hints never authorize calls or delivery. A newer poll that drops a head stops its next call, including after a provider wait or failover. A failed repository poll holds new calls for that repository until a later healthy tick. Calls already in flight can finish. Different revisions can run concurrently. A batch allows one simultaneous model call per configured provider family, up to three. Drain mode adds a single job slot to overlap preparation and delivery with those calls. Each Git command runs in its own repository path. GitHub publication is serialized, with the usual final head and receipt checks. Pausing stops subsequent discovery polls. A poll already in flight can finish.

## Planner

[planner.py](../planner.py) scores the whole PR before splitting it. Use `cuttlecouncil plan REPO NUMBER` to preview the default rules. The [optional Jev planner](shadow.md) can change the live decision after the CI wait.

| Signal | Points |
| --- | ---: |
| Access control, persistent state, concurrency or delivery risk in a path or changed code | 4 for one area, 5 for multiple |
| At least 300 changed lines, 12 files, or 4 code directories | 3 |
| Otherwise at least 80 changed lines or 5 files | 1 |
| Net removal of assertion-like lines in test files | 3 |
| Reported patch coverage below 80% on a code change | 3 |
| Unknown coverage and no detected assertion additions on a code change | 1 |
| One or more failed, cancelled, timed-out or action-required checks | 3 |

Scores below 4 request one pass. Zero points with up to 30 lines and two files requests low effort. Other single passes request medium effort. Scores of 4–7 add a second pass. At 8 or more, all three roles are requested. Multi-pass reviews request high effort. Documentation-only changes cap at two points.

Within a chunk the supervisor reserves the correctness provider before launching optional roles. As soon as the claim succeeds, independent roles can run alongside it. A verified cache hit also satisfies admission. If the first reservation fails, no optional role starts for that chunk and the ordinary deferral policy applies. The second pass targets regression cases when tests look thin, otherwise resilience. The third covers the remaining role. Codex and Claude get explicit effort flags. Gemini keeps the selected model preset. Read `show JOB_ID` for actual reviewer selections, returned model metadata, and any skipped roles.

Test detection is heuristic. A file name or assertion does not prove behavior is exercised. Coverage uses the lowest explicit “patch coverage” or “diff coverage” percentage found in check names, titles or summaries for the head at planning time. A green check, pending job or overall project metric alone gives no patch coverage. Later CI changes do not trigger another model run.

## Routing

A provider family can run one review at a time, even during failover. A busy provider can still take a later role. If all available choices are busy, the worker waits, checks the cache again and remeasures free providers after a slot opens. Concurrent identical requests share one in-flight digest. Admission, cooldown events and outcome writes are synchronized so overlapping reviews cannot overwrite each other’s state. A pause prevents new calls while in-flight work finishes. Each revision still has one publisher.

If no eligible provider is ready and the nearest cooldown ends within five seconds, the router gives that selection one extra check. The wait releases the scheduling lock and can end early when a busy candidate finishes. If the deadline passed during another quota check, the router checks again immediately. Fresh sign-in, quota, reserve and review eligibility checks still apply. A renewed hold cannot restart the timer for that selection. The five seconds cap the added wait only. CLI probes and existing waits for busy providers can take longer.

The router uses smooth weighted round robin. For each provider with measured windows, weight is the smallest remaining fraction minus `reserve` (default 0.10), floored at zero. A preferred provider gets a 1.75× multiplier. Unknown Codex or Gemini balances make that provider unavailable. Claude without a numeric signal uses a scheduling weight of 0.35. That is not a measured 35% balance.

Codex uses app-server rate limits. Antigravity checks the reported Gemini weekly and five-hour buckets. At least one must be present and all reported Gemini windows must be usable. Claude reads usage events as they stream, even on failed calls. The fullest measured window sets the remaining fraction. The router can try a different eligible CLI after a failure. It never retries the same selection in one dispatch. No daily job cap is applied.

Claude has a 240, 360 or 600 second budget at low, medium or high depth, with a 180 second idle timeout. Codex has a 240 second limit. Antigravity has a 240 second print timeout plus 30 seconds for the process to finish.

| Signal | When the selection can run again |
| --- | --- |
| Exhausted quota with a reported reset | After all exhausted windows reset and a fresh check passes |
| Claude `allowed_warning` | Still eligible when the event confirms usage credits are off, overage is inactive, and every reported window has usable measurements and a future reset with more than the reserve left. |
| Incomplete Claude warning, reserve reached, overage, credit requirement or rejection | Wait for the latest applicable reset, with a 30-minute fallback for missing resets. A later warning or success cannot lift an active hold. |
| Login unavailable | When the next login check succeeds. With notifications enabled, macOS alerts once per transition during dispatch. |
| Status check timeout, unavailable quota or reserve reached | The next qualifying check. A failed probe never authorizes a review. |
| Invalid line reference | Only this provider and review digest are blocked for 30 minutes. Other reviews can proceed. |
| Review timeout or provider service error | After 5, 10, 20 and then 30 minutes, counting timeouts and service errors since the last success |
| Invalid review response or rejected finding text | After 2, 4, 8, 16 and then 30 minutes, based on consecutive failed calls |
| Usage limit without a reset, unrecognized CLI failure or I/O error | After 30 minutes |

A successful validated call resets that selection’s failure count. Cache hits, quota probes and successes on other providers leave it unchanged. A provider hold takes precedence over local backoff. A deadline is the earliest possible eligibility time. Waiting jobs still use their ordinary retry schedule. The local routing file stores only the latest timing, status and quota summary for each selection and temporary review digest exclusions. No new prompt, output or exception text is recorded.

Initial role assignments are distinct **within each chunk**. With one eligible provider the primary pass still runs and missing extra roles are recorded. If no primary is available, the job waits. Each role can incur one call per chunk plus failover attempts. A single PR can consume several calls. A cached validated answer for the same repository, prompt and effort can be reused when its provider remains selected. Retries are local to this machine.

## Follow-up scope

Incremental review is opt-in. The supervisor requires a complete full baseline under the same local review code, repository and provider configuration. It checks the latest prior record, base tip, merge base and Git ancestry. Old or incomplete records, changed rules, higher review depth, a previous incremental pass, serious prior findings (P0/P1), removed assertions, unresolved or failing checks, and missing checks on code changes all require a full review.

High depth normally requires full review. One deterministic exception covers a small push inside a broad PR. Both plans must be broad and high with matching roles and focus, checks present with none pending or failed, no listed domain risk and no known patch coverage below 80%. The full baseline must have fresh, verified passes. It may be clear with zero observations, or contain only P2/P3 findings. In the latter case CC checks every original observation against the saved answer and requires all locations to match the report, including related findings. Missing or inconsistent evidence keeps the full scope. A retry or approval exception disqualifies the path.

* Allow up to three existing files and 1–79 changed lines. Always retain changed files and all prior finding paths. For Markdown edits with only documentation findings or none, those files suffice. For other Markdown follow-ups or additive tests with an assertion, keep every implementation file and tests in directories with changed files or previous findings. Reject test deletions, skip markers, error branches, dependency files, risky edits and mode changes. Mixed pushes and production edits in a broad high-depth plan keep the full scope.
* This rule preserves the whole-PR reviewer plan and can reduce chunks. Filename and text heuristics can miss connections to omitted files. The next push requires a new full baseline. Learned forecasts and agent signals do not authorize omissions.

The comparison between heads only selects paths. The submitted patch comes from the current merge base so GitHub anchors stay valid. Changed paths and previously flagged paths must form a proper subset with unambiguous file headers and added lines. A missing path, gitlink or ambiguous selection falls back to full coverage. Earlier model prose never enters a new prompt. The entire original patch still passes the filename, size, binary and Gitleaks checks before any call. A receipt identifies the baseline, number of selected files and number with previous findings. A subsequent push gets a full review to avoid chains of narrower results.

With incremental review enabled, single-chunk full high-depth Jev repeats can point reviewers to up to six ranges of recent additions. This uses the existing local comparison against a complete full review with the same policy and base. Only line numbers already eligible as evidence in the current prompt are used. The prompt still contains the entire patch and requires a full review. Every planned reviewer remains assigned. The local scope reports the count as `repeat_ranges`.

If a pending snapshot is the remaining CI obstacle, the live worker checks both immutable commits in a single GitHub GraphQL read with a five-second timeout. The original planning snapshots stay intact. Both commits require complete check lists, no check count reduction, a successful check run, no failures or unfinished checks and unchanged coverage evidence. Only the receipt matching the exact app and head is excluded. Unavailable data, more than 100 contexts on either commit, changed coverage or known coverage below 80% preserve full review.

The worker continues immediately with fresh review work if CI is still running. During a multi-chunk review it can try once more at a later chunk after a poll interval has elapsed. Only remaining eligible clean panels can be reused. There is no extra grace period or classifier call. A preview stays conservative. The GitHub lookup uses commit IDs and the registered repository, never feedback signals or cached CI outcomes.

### Verified reuse on full reviews

With incremental review enabled, a full multi-chunk plan can reuse a whole clean panel. This is separate from omitting files on smaller follow-ups. A full review keeps every chunk and every planned role. The supervisor still scans the full current patch and every fragment and checks the live head before publication.

* Ignore only superseded queue records with no work beyond waiting. The latest earlier review on the same PR must have finished the full plan under the same repository, policy, configured providers, base tip and merge base. The old head must be an ancestor. Pending, missing or failing CI, removed assertions, approval exceptions, evidence retries, serious findings and incomplete baselines disqualify it. When a full baseline includes reused panels, only its own fresh, verified panels can be reused. Cached panels cannot supply a chain of hits.
* The whole-PR plan, risk reasons, focus, CI signals and indexed context summaries must match, apart from line-count variation. The planner still scores exact churn. For multi-chunk prompts at or above its 300-line threshold, it reports the size as `300+`. The current numbered patch, surrounding context, instructions and effort for every reused role must match the original input. A shifted chunk boundary can cause a miss.
* A chunk containing any edited or previously flagged file gets fresh work. This includes changes elsewhere in a split file. The supervisor reconstructs each pass from the local answer and checks its digest, original attempt identity, role, provider, verification flag, clean result and distinct provider family. If any member fails, the entire chunk follows normal scheduling. The job and cache are trusted local state. This checks consistency, not authenticity against a malicious local writer.
* Multi-chunk retry cache keys in this mode include the PR, head, bases and policy. An older prompt-only entry cannot override an invalid baseline. This can cost more calls on ambiguous follow-ups. Single-chunk cache behavior is unchanged. A new version needs a fresh eligible baseline.
* Reused results retain their original attempt IDs with `cached=true`. Receipts disclose the baseline, number of reused chunks and passes. A cached answer is never a new trial for learning. A count of reused passes cannot measure subscription credits. Provider quotas, retries and context costs vary.

## Evidence checks

Each provider must return a short verbatim excerpt from the cited added line in the fragment it saw. The supervisor checks every excerpt before deduplication and drops the evidence field before writing a successful result or posting. A quote from a different chunk of the same generated line does not count. This verifies the location and presence of the text. It cannot establish whether the reported behavior is a bug.

If evidence is missing or mismatched on valid added lines, the supervisor can spend one extra subscription call per PR head across all roles and chunks. A different eligible provider checks every cited location using the target lines and up to two visible added lines on either side. No previous answer is included. The focused prompt passes a fresh local scan. If the window exceeds 8,192 bytes, the original scanned prompt is used instead. The supervisor rechecks quota and revision. A sibling provider may verify once free. No retry answer is cached. Only independently validated findings on the exact target set can replace the failed answer.

If a well-formed independent response omits a target, the entire disputed pass is withheld. CC continues the remaining work. A partial report requires a verified pass on every chunk and at least one verified finding from other passes. The receipt explicitly marks the missing role and unconfirmed citations. It cannot be a clean result or a complete reuse baseline. If coverage is missing, verified findings from successful passes stay local. Invalid locations, scanner failures and unavailable verification still stop the review.

After that independent attempt finishes with a verified replacement or a valid abstention, a later chunk can have another optional pass with a bad quote on a visible added line. CC withholds that entire pass and continues without spending a second repair call. Publication also requires a verified correctness pass on each such chunk. A later mandatory mismatch still stops the review. On resumption CC checks every withheld role against its revision, fragment and prompt digest before reuse or dispatch. A changed binding stops the review.

An interruption during verification stops the review. After an independent abstention, a later provider delay or poll outage can defer the job normally. On resumption CC scans the patch again and checks the saved chunk, role and prompt digest against the same repository, revision, merge base and review policy. A mismatch stops publication. The disputed pass stays withheld, the extra call stays spent and every other pass must still satisfy the usual cache and coverage checks.

## Limits and recovery

- The supervisor allows 3,000,000 raw patch bytes and 36 numbered chunks on the first attempt. Both planning paths and the review reader enforce the same raw byte limit. The fragment limit applies to the selected scope after numbering. The local preview and shadow analysis retain their smaller budgets. The supervisor preserves the revision binding of legacy `retry-large` requests. Each chunk is limited to 96,000 UTF-8 bytes excluding instructions. Larger inputs stop before reviewer dispatch. The complete patch and individual prompts still pass through local scanning. Binary patches and blocked credential files stay withheld. The independent source inspection and optional context budgets are unchanged. The splitter keeps files together when possible, then whole hunks, then complete lines. It repeats file headers, recalculates hunk ranges and permits comments only on the added lines in that chunk. For oversized lines containing JSON arrays, the splitter keeps complete array items together, labels partial lines and pairs adjacent oversized replacements by item position. Each fragment retains its original Git line. Distinct defects can share an evidence location. An indivisible line or item that cannot fit stops the entire review.
- Multi-part reviews scan the original diff and every prepared prompt before the first call. Large files can now require multiple passes. A reviewer can miss relationships across chunks.
- Models return at most five findings per pass. The supervisor keeps one finding per added line, favoring higher severity across passes. Deleted-only defects may have no eligible anchor.
- Each discovery window has six job starts by default or twelve in drain mode, including workers already running. A new poll with at least one healthy repository refills the available budget without accumulating unused credits. A worker reserves a slot before starting. A first-time CI grace deferral returns the slot immediately so the worker can pick up the next eligible revision. On the next successful poll for that repository, a free worker can replan a still-eligible head even while another review is running. This uses fresh CI evidence and consumes a slot, even if checks are still pending. A revision can take CI grace only once. After eight renewals, the batch drains so updates and approvals can take the service lock. A full window leaves queued work for the next poll or invocation. A subscription deferral stops further admissions for that batch. The menu and terminal show the current phase. The result command includes cumulative seconds for queue, CI grace, review, provider hold and publication when observed. Model seconds are part of review time and include failed CLI attempts. Cached answers add no model time.
- If all attempted mandatory providers return malformed responses, a fresh poll can retry after the initial two-minute response cooldown. This fast recovery is limited to once per head and consumes a job slot. Subsequent failures use normal provider backoff. Invalid citations, operator retries and spent evidence retries cannot use this shortcut.
- If Git fails to fetch missing objects before the first review, the worker releases its slot. The next successful poll can try once more for that same eligible head. A second failure leaves the job incomplete. Origin mismatches, later Git errors, scanner holds and evidence failures never trigger this retry.
- Failed publication retries use backoff and a revision marker to avoid duplicate posts. A race is still possible between independent hosts or a PR update and the GitHub API call.
- The queue, cache, attempt ledger and configuration live under `~/.local/share/pr-supervisor`. Run `status` to list recent IDs, `show JOB_ID` for evidence, `retry JOB_ID` to requeue. History is retained until you remove it.

### Pass attribution

Local job records contain a `passes` list in plan order. Each successful pass points to the original `attempt_id` in the daily outcomes log and review cache. The pass includes the provider, returned model when available, effort, role, chunk, context digest shared across roles, role-specific prompt digest, original duration and cache status. A cached replay keeps the same pass and observation IDs. Count each original ID only once. Older cached responses get stable derived references and unknown durations. Older jobs without these records cannot establish individual accuracy.

Each pass retains all verified observations before merging, even when several claims cite one line. An observation contains a stable ID, a zero-based index into that original cache answer, severity and an opaque anchor reference. Always match the original attempt ID before resolving a cache index because a new answer may replace the file. Shared anchors alone cannot establish that two reports identify the same bug. A clean pass has an empty list. Failed attempts remain in the outcomes log and skipped roles stay explicit on the job.

Only the existing combined findings go to GitHub. As before, the first valid finding at each anchor within an answer competes with other roles by severity. Raw quotes and prompts are excluded from the attribution records. Keep local caches private, as they contain normalized finding text.

### Admission and latency

The planner ignores its own receipt check only when the GitHub Actions app, check name and external ID for this head all match. Other CI results keep their usual effect.

Weighted routing compares up to nine successful calls over the past day per configured model, effort and input size band. At least two eligible models need three comparable observations each. The median duration adjusts selection weights by at most 15% either way. The local history holds timestamps and durations only. Reserves, provider holds and distinct initial assignments still apply.

## What we learned from CodexBar

[Peter Steinberger’s CodexBar](https://github.com/steipete/CodexBar) inspired the compact quota windows, reset hints and quick glance at provider health. Its [package manifest](https://github.com/steipete/CodexBar/blob/main/Package.swift) separates a reusable core from its UI and CLI. CuttleCouncil follows a similar pattern with one Python snapshot for macOS, Waybar and terminal consumers. CodexBar is a design reference. CuttleCouncil contains no bundled CodexBar code and requires no CodexBar account or installation.

The most useful place to collaborate is the [usage JSON interface](https://github.com/steipete/CodexBar/blob/main/docs/cli.md). A portable contract fixture could cover a known zero, a missing window, stale observations, explicit reset times and unknown cadence. Consumers should be able to display those without inferring eligibility. An optional display adapter would need an explicit opt-in, compatible source and account selection, and provenance on every reading. Scheduler decisions stay with the configured first-party CLI checks.

Keep update trust separate. CodexBar uses [Sparkle](https://sparkle-project.org/documentation/) for Mac distribution. A shared update feed would couple independent publishers, app identities and release policies. CuttleCouncil currently updates a paired, locally built app and Python service. If signed Mac distribution becomes useful, reuse Sparkle with a separate publisher identity, keys and appcast.
