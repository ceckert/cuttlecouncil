# A field guide to unattended PR reviews

The first question on a slow PR is “which commit is everyone looking at?” A reviewer can finish while you push a fix. A check can still be catching up. An empty queue can mean a job stopped before it had anything to publish.

## Start with a single repository

1. Pick a trusted clone. Keep your normal GitHub CI. Choose one [supported CLI](setup.md#2-sign-in-to-the-providers-you-want) whose account permits the workflow and whose provider may receive the patch. Verify account-level spending controls.
2. Use `cuttlecouncil plan my-app 42` before starting the timer. Check which file counts, risks and coverage signals led to the plan. Missing coverage means unknown.
3. Use `seed` to skip old revisions, then start the service. Leave posting off for the first change. Inspect local findings against your diff.
4. Turn on posting and clean receipts when you want collaborators and agents to see completion. Only one machine should run the timer for a repository. On a second workstation, try the offline demo or plan a change without starting another timer.

## Read the receipt

Run `cuttlecouncil result my-app 42` from the supervisor host. Check the full head SHA first. On GitHub, look for the PR author's submitted comment review at that exact commit. The [agent skill](../skills/cuttlecouncil/SKILL.md) explains the hidden marker.

| What you see | What to do |
| --- | --- |
| Clean or inline findings | Read the scope and findings. Check CI and approvals separately. |
| Partial review, 2/3 passes | Read which role was skipped. If resilience was missing on a refund change, manually check what happens when a worker retries after a timeout. |
| Delivery unconfirmed | Check the linked PR for a receipt at that revision. Older failures remain in Jobs. Avoid retrying a merged PR. |
| Pending publication | Give delivery time to retry. Check the current head again before intervening. |
| Incomplete or interrupted | Inspect the local job with `cuttlecouncil show JOB_ID`. Check Git access, scanner availability and citation failures. Fix the cause before a manual retry. |
| Patch exceeds byte or fragment limit | [Automatic large reviews](setup.md#automatic-large-reviews) allow up to 3,000,000 raw bytes and 36 numbered chunks. Split larger patches and push a new revision. |
| Legacy filename hold | The next eligible batch repeats local scans automatically. |
| Security hold | Follow [local inspection instructions](setup.md#inspect-a-withheld-review). Avoid copying the blocked patch into another reviewer. |

A receipt records work performed. It cannot establish that a bug is fixed. One role can require several calls if a patch spans multiple chunks, and a provider can time out after consuming quota.

## Diagnose delays before tuning

* **Queue time** measures waiting for a worker. Check the poll timestamp, service state and eligible PRs before adding capacity.
* **CI grace** gives test evidence another poll to arrive. A fresh signal can change how many reviewers are useful.
* **Review time** includes routing, validation and model work. Parallel model seconds can exceed wall time. A status timeout and an exhausted quota are different events.
* **Publication time** measures delivery to GitHub. Avoid requesting a second review while a completed result is waiting to post.

Compare similar changes by role count and chunk count. Track incomplete jobs separately from partial receipts and report the denominator. A rush of small documentation fixes can make aggregate completion look better even when three-role coverage has fallen.

## Share a useful bug report

Describe your OS, CLI version, timing phase and a minimal synthetic example. A test fixture with invented paths is ideal. Keep real diffs, account data, local logs and complete job files private. [Report security concerns privately](../SECURITY.md#report-a-vulnerability).
