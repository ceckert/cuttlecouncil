# From a push to an inline review

1. A user timer runs `tick`. An exclusive file lock keeps workers on this machine from overlapping. `gh pr list` reads up to 200 open PRs per repository authored by the current login. Drafts and cross-repository heads are excluded.
2. Each new repository, PR number and head SHA gets a local job. A changed head supersedes queued work. A base-only update does not trigger a fresh review. Git fetches missing commit objects and computes the merge base without checking out a branch.
3. The planner reads line counts, paths, zero-context changes and check runs for that head. The review patch includes five context lines. No CI logs, PR bodies or review comments enter the prompt.
4. The router reads official CLI quota signals and picks an eligible provider for each role. Each invocation receives a numbered patch and role-specific instructions. The service is sequential. Other reviewers never see a prior model’s answer.
5. The publisher accepts structured findings on added lines. With posting enabled it rechecks the PR and submits a GitHub `COMMENT` review. Clean reviews only publish when receipts are explicitly enabled.

### During long reviews

When a batch runs longer than two minutes, a background thread polls GitHub every two minutes until the batch ends. It updates the last poll time and queues new heads without changing existing jobs. A new revision can therefore appear as `queued` in `result` while another review is running. The next worker tick reconciles superseded heads before dispatch. Reviews, quota updates, and publishing remain sequential. Pausing stops subsequent discovery polls. A poll already in flight can finish.

## Planner

[planner.py](../planner.py) scores the whole PR before splitting it. Use `cuttlecouncil plan REPO NUMBER` to preview the same decision.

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

Correctness goes first. The second pass targets regression cases when tests look thin, otherwise resilience. The third covers the remaining role. Codex and Claude get explicit effort flags. Gemini keeps the selected model preset. Read `show JOB_ID` for actual reviewer selections, returned model metadata, and any skipped roles.

Test detection is heuristic. A file name or assertion does not prove behavior is exercised. Coverage uses the lowest explicit “patch coverage” or “diff coverage” percentage found in check names, titles or summaries for the head at planning time. A green check, pending job or overall project metric alone gives no patch coverage. Later CI changes do not trigger another model run.

## Routing

The router uses smooth weighted round robin. For each provider with measured windows, weight is the smallest remaining fraction minus `reserve` (default 0.10), floored at zero. A preferred provider gets a 1.75× multiplier. Unknown Codex or Gemini balances make that provider unavailable. Claude without a numeric signal uses a scheduling weight of 0.35. That is not a measured 35% balance.

Codex uses app-server rate limits. Antigravity uses Gemini weekly and five-hour buckets. Claude uses rate-limit events from successful or failed CLI calls, read as they stream so that a later timeout cannot discard them. The fullest reported window sets the remaining fraction. Warnings trigger a cooldown until the reported reset. A local timeout or a provider service error says nothing about quota, so it pauses that provider for 5 minutes, doubling on each repeat up to 30 minutes until a review succeeds. Other CLI errors impose a 30-minute cooldown. Every failure permits a different eligible CLI to try.

A Claude review may run for 240, 360 or 600 seconds at low, medium or high depth, and is stopped early after 180 seconds without any output. Codex and Antigravity keep a 240-second limit. No daily job cap is applied.

Provider choices are distinct **within each chunk**. With one eligible provider the primary pass still runs and missing extra roles are recorded. If no primary is available, the job waits. Each role can incur one call per chunk plus failover attempts. A single PR can consume several calls. A cached validated answer for the same repository, prompt and effort can be reused when its provider remains selected. Retries are local to this machine.

## Limits and recovery

- Patches over 384,000 bytes, individual file diffs over 96,000 bytes, binary patches and certain sensitive names are withheld. Large text patches split at file boundaries. A reviewer can miss cross-file relationships across chunks.
- Models return at most five findings per pass. The supervisor keeps one finding per added line, favoring higher severity across passes. Deleted-only defects may have no eligible anchor.
- Each poll starts at most six jobs and stops starting new work after 100 seconds. An existing invocation may continue past that budget.
- Failed publication retries use backoff and a revision marker to avoid duplicate posts. A race is still possible between independent hosts or a PR update and the GitHub API call.
- The queue, cache, attempt ledger and configuration live under `~/.local/share/pr-supervisor`. Run `status` to list recent IDs, `show JOB_ID` for evidence, `retry JOB_ID` to requeue. History is retained until you remove it.
