# Workstation setup

Start with one trusted GitHub.com repository. Use one active workstation per repository. Two machines have separate queues and can both spend quota or race to publish a comment. To try Omarchy beside an active Mac, use a separate sample repository or run only `plan` on Linux.

## Performance and Routing

Read the [menu and grading guide](learning-menu.md) for score interpretation, cached passes, private inspection and owner-confirmed judgments.

## 1. Install the tools

Use a normal desktop account. The runtime is Python 3.12+ with the standard library, Git, GitHub CLI, Gitleaks 8 with `stdin` support, and one or more provider CLIs. No Python packages or server port are required.

**macOS with Homebrew**

~~~sh
brew install python git gh gitleaks
~~~

**Omarchy or Arch Linux**

~~~sh
sudo pacman -Syu --needed python git github-cli gitleaks
~~~

**Other Linux workstations**

Install Git, Python 3.12+, [GitHub CLI](https://cli.github.com/) and [Gitleaks](https://github.com/gitleaks/gitleaks/releases) for your distribution and CPU. A systemd user session is required only for the bundled Linux timer. Run `cuttlecouncil tick` from your own scheduler otherwise.

~~~sh
python3 --version
git --version
gh --version
gitleaks version
gh auth login --hostname github.com
gh auth status
~~~

For HTTPS clones, `gh auth setup-git` can configure Git’s credential helper. For SSH clones, make sure your login session’s SSH agent can read the repository without prompting. When commits are missing, CC passes the timer’s current `SSH_AUTH_SOCK` to Git for a matching GitHub SSH origin. It never stores the socket path. A working terminal and a background timer can have different environments. If the timer has no agent, Git can still use its normal noninteractive configuration or already-fetched commits.

### Windows and WSL2

The offline demo runs in a Windows terminal with `python -IB demo.py`. The supervisor uses POSIX file locking, process groups and a shell launcher. Run it inside a WSL2 Linux distribution. Use its Linux Python, CLIs and logins, with the project and CC state in the Linux home directory. The setup steps below run in the Linux shell. Do not register a second copy of the same repository on another active workstation.

To check timer support, run `systemctl --user show --property=Version` inside the distribution. If there is no user manager, skip `service` and use the manual or scheduled tick below. WSL must be running for reviews to progress.

## 2. Sign in to the providers you want

Use each vendor’s official install and subscription login. Check the plan, model availability, code-sharing policy and overage controls first. See [privacy and billing](../SECURITY.md).

| CLI | Sign in | Verify | Default selection |
| --- | --- | --- | --- |
| [Codex](https://developers.openai.com/codex/cli/) | `codex login` with ChatGPT | `codex login status` | CLI default |
| [Claude Code](https://code.claude.com/docs/en/overview) | `claude auth login` with Claude | `claude --restricted auth status --json` | Opus |
| [Antigravity](https://antigravity.google/docs/cli/) | `agy login` | `agy login --status` and `agy usage --json` | Gemini Helium Medium |

Run sign-in yourself. Keep tokens and provider configuration out of Git and issue reports. Check that your CLIs support the flags in [review.py](../review.py). Older versions may fail closed. Only enable providers you authorize to receive code from **every registered repository**.

## 3. Install and inspect

~~~sh
git clone https://github.com/ceckert/cuttlecouncil.git
cd cuttlecouncil
python3 -IB -m unittest discover
python3 -I supervisor.py preflight codex claude agy
python3 -I supervisor.py setup ~/src/my-app ~/src/my-api
export PATH="$HOME/.local/bin:$PATH"
cuttlecouncil providers codex claude agy
cuttlecouncil doctor --strict
cuttlecouncil quota
cuttlecouncil status
~~~

Replace the two example paths with your clones. One path is enough. Add `~/.local/bin` to your shell PATH for future terminals. The installer reads each `origin`, copies the runtime to `~/.local/share/pr-supervisor` and captures the login shell’s CLI directories. Existing settings and job records survive setup. Use canonical owner and repo casing. HTTPS, SSH and `git@github.com:owner/name.git` are supported. Each short repository name must be unique.

Choose only installed providers for both `preflight` and `providers`. Before setup, `python3 -I supervisor.py preflight claude` checks Git, GitHub CLI, Gitleaks and Claude against the launcher's absolute search path. It exits 1 for missing tools without executing them, writing settings or contacting a service. With no names it uses your selected providers, defaulting to Codex. The check covers executable discovery only. Verify tool versions and GitHub authentication separately.

Fresh installs select Codex only and keep posting off. `providers` replaces the pool. Use `cuttlecouncil providers claude` for Opus only. `doctor` reports all adapters, including unselected ones. `quota` checks only selected providers. Neither submits a review.

`doctor --strict` runs login status checks only for selected providers. It exits 1 for missing required tools or an unconfirmed selected login. Plain `doctor` remains advisory. Neither command establishes quota availability.

If a new tool works in your shell but CC reports it missing, the launcher may still have the PATH saved at setup. Run the following in your normal login shell after your tools are on an absolute PATH. Using the installed supervisor preserves the current runtime, registered clones and provider selection.

~~~sh
python3 -I ~/.local/share/pr-supervisor/supervisor.py preflight
python3 -I ~/.local/share/pr-supervisor/supervisor.py setup
~/.local/bin/cuttlecouncil preflight
~/.local/bin/cuttlecouncil doctor --strict
~~~

## 4. Test with a PR

Pick an open, non-draft PR you authored from a branch in the same repository. Use the **GitHub repository name** and number.

~~~sh
cuttlecouncil plan my-app 42
~~~

Expect a depth, roles, reasons, file counts and CI evidence. The preview uses local rules, reads GitHub and may fetch missing Git objects. It performs no inference, writes no review and leaves the worktree alone. With [Jev](shadow.md) configured, the live review can choose a different depth, role set or follow-up scope.

For a narrow first live test, register only the sample repository. Run the following with the timer still off.

~~~sh
cuttlecouncil seed
cuttlecouncil status
~~~

`seed` marks existing heads as baseline. Push a new commit to the sample branch, then run the following. This step sends the committed patch to the selected provider or providers.

~~~sh
cuttlecouncil tick
cuttlecouncil latest
cuttlecouncil dashboard
~~~

Expect `clear` or `findings`. A second `tick` on the same revision should leave the attempt count unchanged. To include every current PR instead, skip `seed`. For a single baseline job use `cuttlecouncil retry JOB_ID` followed by `tick`. Copy the full ID from `status`.

## 5. Run automatically

~~~sh
cuttlecouncil service
cuttlecouncil status
~~~

On non-systemd Linux, or WSL2 without a running systemd user manager, skip `service`. Once ready to start reviews, run `~/.local/bin/cuttlecouncil tick` manually or schedule it with a single user-level scheduler while the session is available. A tick can use provider quota and publish if configured. Avoid running another timer in parallel.

The Linux installer probes the user manager and checks both unit files for naming conflicts before writing. If installation fails, it attempts to restore previous unit contents and timer state. Check `systemctl --user status cuttlecouncil.timer` before retrying.

On macOS this registers a per-login LaunchAgent. On Linux it enables a systemd user timer. The first run can start immediately. Sleep and logout can delay work. When upgrading from the two-minute timer, wait for active reviews to finish before running `cuttlecouncil service` again. On Linux also run `systemctl --user restart cuttlecouncil.timer` to apply the new schedule. Polling needs no inbound webhook or Git hook.

~~~sh
# macOS
launchctl print "gui/$(id -u)/local.pr-supervisor"
tail -n 20 ~/.local/share/pr-supervisor/service.log
tail -n 20 ~/.local/share/pr-supervisor/service.err

# Linux
systemctl --user list-timers cuttlecouncil.timer
journalctl --user -u cuttlecouncil.service -n 20
~~~

After checking local output, enable publishing with `cuttlecouncil posting on`. It applies to future work, including queued jobs. Old local findings stay local unless retried. To change settings safely, pause, let any running command finish, make the change and resume. `pause` cannot recall a submitted prompt or comment.

### Read the whole receipt

The `review-adaptive-v6` reviewer ranks up to two test scenarios per fragment. Trusted zero-hit additions come first, followed by changes since the previous head and Jev's relative concurrency and test-gap signals. Only visible added anchors qualify. Uninstrumented lines remain unknown. CC scans the resulting prompt and binds it to cache and evidence checks. A shadow proposal tests deferring one specialist on small, quiet, single-fragment repeats with successful checks and a clean, verified prior panel. Independent reviews continue at full strength. See [local comparisons](feedback.md#compare-results-by-repository).

On a busy queue, delivery retries, operator requests and jobs waiting ten minutes retain priority. Among remaining work, ready changes up to 80 lines and four files get first choice. Every third admission protects the oldest eligible large change (at least 300 lines or ten files) outside the blocked tier. Poll refills preserve the turn within a batch. Provider and queue limits are unchanged.

The `review-contracts-v5` reviewer checks migration support, helper defaults and earlier returns, including guards outside visible hunks. Lost-update claims need evidence of writer overlap or a concurrency contract. The reviewer reserves P1 for serious failures with a reachable trigger. Trace the failure through its last guard and rate the demonstrated consequence. When a failure depends on live deployment state, the reviewer must identify evidence for each prerequisite. An observed incident is unnecessary when a supported path establishes the harm. It asks for a supported path or contract and distinguishes existing behavior from new regressions. This version starts a fresh audit cohort. The next review can need a full pass because policy and prompt hashes change.

A receipt can mark two observations as **Possible overlap**. Each must come from a different verified role in the same chunk and context, on the same file within 24 lines. The comparison requires shared language in the trigger, mechanism and consequence. It ignores proposed fixes, uses stricter overlap across different lines and leaves ambiguous matches separate. A pair can still describe two defects.

**Shared remedy** identifies separate failure paths that can be addressed together. This requires the same verified role and location checks as overlap grouping. Two rollback branches can both require revision ownership. Other paths require identical specific advice naming a common failing operation and corroborating impact. Both findings keep their own citation, priority and repair record.

Reports one line apart can cite an operation and its error handling separately. CC allows more variation in the wording when both reviewers name the same operation and failure and describe a similar impact. Conflicting identifiers or status codes keep neighboring reports separate. When both would qualify for inline comments, a matched pair shares one thread at the higher priority with both locations shown. No extra thread is opened in its place.

Different priority ratings do not prevent grouping. On the same cited line, an explicit switch of a named enable flag from true to false can match a reviewer describing the corresponding disable action, and vice versa. Opposite directions stay separate. An additional condition, an ambiguous target or insufficient shared evidence can prevent a match.

Two additional wording checks apply only at the same line. “Not yet cached” can describe a lookup in progress when both accounts identify the same lookup and invalidation operations and describe a later stale write. A skipped test check can also be described as a regression going unnoticed or a test passing despite the defect. Both accounts must identify a skipped check and tie the impact to the same affected subject. Each rule still requires a unique pair from verified roles.

CC labels related configuration and implementation findings **Linked findings** when the implementation report explicitly names the configuration file, both describe disabling a previously enabled Terraform resource with the same environment and resource subject, and both identify a plan blocked by lifecycle protection. This cross-file check requires the same patch context and independent verified roles. It keeps both locations and ratings, even if one report also covers another resource. References to a basename alone do not qualify.

An explicit switch from true to false can match a disablement when both reports establish the protected resource and the same environment's blocked plan. A later explanation of why mitigation does not work can follow the failure. Reversed transitions remain separate.

For a failed CronJob listing, one reviewer may explicitly describe running without dry-run. A same-line match requires both reviewers to describe the discarded error, empty result and consequences for suspension and resumption. Conflicting execution modes or status codes prevent this match.

For adjacent audit failures, a source locator can differ when both accounts name at least two shared operations, the same response status, a committed update, an audit failure and a retry that loses the distinction between old and new values. Numeric business conditions remain significant.

Both descriptions, ratings and locations remain available. The higher priority comes first. An inline thread can include a report on another line in the same file, with its location shown. Long summaries revert to separate entries before shortening. Local counts, repair evidence, feedback IDs, grading, follow-up scope and routing are unchanged. No extra model calls are made for grouping.

Council opens at most three inline threads per commit, highest severity first. After the first Council receipt on a PR, only new or escalated P0/P1 findings qualify for inline discussion. A prior finding of equal or greater severity at the same file and line, or with the same wording in the same file, goes in the receipt. If local history cannot be matched to the earlier GitHub reviews, all findings stay in the receipt.

Before opening a thread, Council checks the exact file and added line in GitHub’s PR diff. GitHub can display a rename where local Git sees a new file. Missing patches, context lines and locations that cannot be checked within the 15-second lookup budget stay in the summary. The lookup uses the existing GitHub account and skips REST during a known primary limit. Clean receipts and reviews with no candidate threads skip the lookup.

If GitHub explicitly rejects inline locations with HTTP 422, Council checks the signed-in account, receipts and PR again. It can submit one rescanned, summary-only review for the same open revision. Other failures, including timeouts and ambiguous responses, stay on the normal delivery schedule. No new model calls are needed.

Read the review body as well as the threads. Unthreaded P0/P1 findings are visible there and P2/P3 findings are expandable. Each includes a file and line. For unusually large reports, the receipt marks shortened descriptions and the local job retains the full text. A receipt can report findings with zero inline comments. Existing discussions stay untouched.

These limits affect publication only. High-risk changes still get the full review plan. Before another subscription call, the worker checks the latest discovery poll. If that poll has not advanced since the last call on this revision, it refreshes eligible PR metadata through GitHub CLI. A superseded revision stops before the next call once detected. Calls already in flight can finish.

### Check progress from another coding agent

Run `cuttlecouncil result my-app 42` on the workstation hosting the supervisor. It returns JSON for the current SHA, even after a merge. A clean result has `status` set to `clear`. A new revision without a job returns `unseen`. This command does not enqueue a review.

If you want a visible GitHub receipt on clean reviews, enable both `cuttlecouncil posting on` and `cuttlecouncil receipts on`. The receipt is a non-approving review pinned to the SHA. This affects future reviews. `posting off` disables both kinds of publication.

For optional local agent discovery, copy the [skill folder](../skills/cuttlecouncil) to `~/.claude/skills/cuttlecouncil` or `~/.codex/skills/cuttlecouncil`. Review the instructions first and preserve any existing skill with that name.

### Give CI one more poll

By default the supervisor reviews immediately. Run `cuttlecouncil ci-wait on` to give pending checks one extra poll to report a failure or patch coverage before choosing review depth. Turn it off with `cuttlecouncil ci-wait off`.

When checks are pending and neither signal is available, the job stays queued without submitting a prompt. `result` reports `waiting_for_ci: true`. Other PRs can still run. On its next eligible tick the worker refreshes the plan and proceeds even if checks are still pending. The service aims for a 45-second grace period. This is one poll, so discovery time, a busy worker, sleep or a delayed timer can extend it. More frequent polls use more GitHub API requests. They do not submit a second review of the same head. Manual users can run `tick` again. A new head supersedes the waiting job.

With Jev, CI grace enabled and the standard `council-coverage.yml` / `council-lines` collector, small low-risk revisions can bypass the extra poll. The limit is five files and 150 changed lines. Changes to production Go, TypeScript or TSX keep the usual opportunity to collect line evidence, even if tests were added. The same applies to high depth, detected risk areas, removed assertions, new skipped tests, dependency updates and retries. Existing CI failures remain visible. This optimization does not remove any reviewer or authorize reuse of a pending panel.

The worker reads check status while preparing the triage diff. It overlaps local indexing and the exact-head coverage lookup with preparation and scanning of reviewer prompts. All scans and evidence checks still finish before inference.

No wait applies when check data is unavailable, a check already failed, or patch coverage is reported. Later CI changes never trigger a second review of a completed head.

## Follow-up reviews

Run `cuttlecouncil plan my-app 42` on an eligible PR. The `follow_up_preview` object shows whether narrowing is enabled, which files would be sent in an eligible follow-up, the raw patch sizes and both chunk counts. A full plan includes a reason. Preview reads GitHub and local Git. It makes no model call and posts nothing. Some file types require local safety checks even during a preview. The real review runs all safety checks.

Run `cuttlecouncil incremental on` to opt in for future reviews on this workstation. Use `cuttlecouncil incremental off` to return to full reviews. The first review after upgrading uses the full patch. The planner always assesses the whole PR. When a follow-up qualifies, each selected file gets its entire current PR diff, including any earlier changes. A file with a previous finding stays in scope even if the latest push left it untouched. See the [fallback rules](design.md#follow-up-scope).

For an otherwise eligible repeat with pending checks, CC verifies both revisions again before reducing work. See [follow-up scope](design.md#follow-up-scope) for the limits. A request failure keeps the full review. `feedback trends` counts these lookups by final result under `ci_refresh_*` and reports revisions that actually narrowed scope or reused a panel under `focused_after_refresh`.

On full reviews with multiple chunks, the same opt-in also enables [verified reuse](design.md#verified-reuse-on-full-reviews). If the entire earlier panel for a chunk is clean and its inputs still match, Council can use those verified results again. Changes to any part of a file invalidate reuse for all chunks containing it. The full patch still goes through the local safeguards. Expect no savings until an eligible full review finishes. No approval or provider setup is needed beyond normal review configuration.

Read `scope`, `reuse` and `complete` in `cuttlecouncil result my-app 42`. When present, `reuse` lists the baseline SHA, one-based chunk numbers and number of reused passes. Completion describes the planned passes for that scope. A narrower review can miss interactions with omitted files. A clean follow-up cannot establish that a specific earlier finding was fixed. The same chunk count can still mean the same number of CLI calls.

## Automatic feedback

No grading step is required. On idle polls with posting enabled, Council checks up to six recent completed review revisions in one read-only GitHub request per minute. It looks back seven days and throttles repeat lookups. The request sends repository identifiers, PR numbers and commit IDs to GitHub. It fetches check metadata and the PR decision, without comments, conversations, source text or logs. There is no inference request for feedback. A moved PR can still supply checks for the original commit. Its new decision cannot carry back. Rollups over 100 contexts, missing results and inconclusive checks can remain unknown. Green checks describe the observed checks only. They do not establish coverage or label a review clean.

The local [repair skill](../skills/cuttlecouncil/SKILL.md) automatically records clear steering during a repair with `cuttlecouncil feedback signal REPO NUMBER FULL_SHA CODE`. It uses a fixed vocabulary and skips ambiguity. This is optional context for analysis. Agents still submit matching fail/pass evidence with `feedback repair`. CC never reads private chat history. Provider approvals, a merge and a quiet review cannot confirm a fix.

During an authorized investigation or repair, the skill asks agents to give the requester concrete evidence and a next action. For an independently assessed finding without a repair proof, agents submit `cuttlecouncil feedback review ID BEFORE_SHA REASON`. See the [reason codes](../skills/cuttlecouncil/SKILL.md#report-an-independent-assessment). The command validates the original observation, registered repository, reviewed head and verified uncached pass. It accepts one reason per ungraded finding. Repeating the same reason is safe. A suggestion cannot override an owner decision or establish a verified fix. The skill leaves status checks read-only. The local feedback list exposes the reason beside its finding, and the feedback history retains it after a later decision.

Use `feedback trends` to compare `reviewer_feedback` with `reviewer_eligible` (original verified observations, including historical records) and inspect counts such as `reviewer_existing_guard`, `reviewer_priority_high` and `reviewer_state_unknown`. `reviewer_later_graded` counts suggestions followed by a trusted decision. Counts exclude protected families. Review reasons stay local and never become training labels, approval signals or proof. A missing response does not establish agreement.

Run `cuttlecouncil feedback trends` to recompute local totals, daily UTC results, repository groups and forecasts. The supervisor also refreshes a private snapshot roughly hourly when idle, limited to the newest 2,500 job records. Protect the state directory. Keep the outcome ledger, trends, proofs and IDs out of shared logs and PRs.

Run `cuttlecouncil feedback severity` to replay disagreement cases offline. The command returns private observation IDs, ratings, match strength and the reason each case was selected. `feedback trends` includes only aggregate severity counts. Neither command runs a model or assigns grades.

Each comparison requires the same repository, PR, revision, review version, input context and evidence line. Only verified, uncached passes in completed reviews count. Multiple claims from one pass on the same line are ambiguous and skipped. The reviewer denominator counts anchors with independent roles in a review. The repeat denominator counts anchors with the same role in distinct runs. Each anchor counts once per denominator. An anchor can qualify for both.

The idle refresh keeps up to 2,500 panels of hashed references and ratings in private `severity-panels.json` so a later run can be compared after a job is replaced. A run replaced before collection can be missed. Protected families are excluded at collection and replay. `equivalent` means matching structured claims, `possible_overlap` means a corroborated paraphrase and `anchor_only` means the same line could contain different defects. Treat disagreement as a prompt for investigation. It does not establish which severity is right.

* Compare `reviewer_calls / metered_reviews` and `review_seconds / timed_reviews` over time. Omitted bytes measure scope and do not imply a specific saving. Partial reviews are counted separately. Round three includes all later reviews. Repeat size uses the push when measured. Unknown pushes stay separate.
* `verified_fixes` counts confirmed original observations with matching proof. `heads_with_fix` counts revisions with at least one. Multiple observations can describe one defect. Holdout families are excluded from the report and fit. Missing grades stay unknown.
* The shadow forecast estimates the chance of a verified finding being recorded within 24 hours of a completed, uncached review. It uses repository, whole-PR size (under 80 lines or larger), work type and round. Each of up to 100 recent PRs per group contributes its average. Sparse estimates lean toward the repository average. The replay waits a day for outcomes and excludes the current PR from training. It compares cohorts with at least five other families against a repository baseline with at least 20. Lower Brier scores mean better forecasts on these paired cases. Recording rates reflect repair activity and can change as workflows change. Independent evidence is still needed for accuracy and recall. Forecasts never control live routing or scope.

## Desktop companions

**Mac menu bar** · macOS 14+ with Xcode command line tools. From the source checkout run the following.

~~~sh
sh macos/build.sh
mkdir -p ~/Applications
ditto build/CuttleCouncil.app ~/Applications/CuttleCouncil.app
open ~/Applications/CuttleCouncil.app
~~~

Look for the eyes icon or an alert bubble in the menu bar. Click it for balances, recent PR links and pause/resume.

The first time you open this version from `~/Applications/CuttleCouncil.app` or `/Applications/CuttleCouncil.app`, it asks macOS to open the menu bar app at login. If registration fails, retry from **ⓘ → Enable Open at Login**. Use **ⓘ → Open at Login** to change this. If macOS requires approval, choose **Open Login Items** and allow CuttleCouncil in System Settings. Later launches and upgrades respect your choice. Running a build from the checkout leaves Login Items alone.

Quitting closes the UI for this session. The review timer runs separately. The build uses a local ad hoc signature. There is no downloaded binary or Apple account requirement. Quit the app before replacing it.

**Waybar on Omarchy** · First try `cuttlecouncil waybar` in a terminal. In `~/.config/waybar/config.jsonc` add `"custom/cuttlecouncil"` to your existing `modules-right` array. Merge this property into the same top-level object.

~~~json
"custom/cuttlecouncil": {
  "exec": "$HOME/.local/bin/cuttlecouncil waybar",
  "return-type": "json",
  "interval": 30,
  "tooltip": true,
  "on-click": "$HOME/.local/bin/cuttlecouncil quota"
}
~~~

Reload Waybar with your desktop’s restart command. Hover the squid for the full dashboard. Click to refresh CLI balances and wait for the next display update. Optional CSS in `~/.config/waybar/style.css` follows your bar’s font and background.

~~~css
#custom-cuttlecouncil { padding: 0 8px; }
#custom-cuttlecouncil.paused, #custom-cuttlecouncil.stale { opacity: 0.65; }
#custom-cuttlecouncil.poll-error { color: #ed875f; }
~~~

**Terminal** · `cuttlecouncil dashboard` renders the same cached data. `snapshot` emits JSON. The UI reads local state, with no HTTP server. Refresh quotas with `cuttlecouncil quota`. A snapshot also updates when the router measures a new primary review.

Provider health appears once per model, below its quota windows. The last success and call duration refer to live review passes. Cache hits and quota refreshes leave them unchanged. Older installations show the available quota and cooldown information until the updated supervisor records a call.

A recheck time is the earliest time a provider can qualify again. The worker still checks sign-in, reserve and availability before dispatch. Expired holds ask for a refresh, and a stale balance shows the age of the last measured minimum across quota windows. Stale balances are for display only. Refreshing quotas never starts a review.

### Reading the menu bar

**Overview** puts running PRs and their timers above subscription quotas. **Jobs** counts active revisions plus those that need attention. The Needs attention section keeps inspection and security holds, incomplete reviews and interrupted workers visible beyond the 12 recent results. It follows eligible PR heads from each repository’s last successful poll, so a poll error can leave stale entries until the next success. The terminal and Waybar tooltip also list these revisions. A partial receipt stays in history. Use `cuttlecouncil result my-app 42` to check the current revision before taking action. Click a card to open its PR. The app remembers your tab. The top refresh button reads local jobs. Refresh quotas separately to probe provider CLIs.

**Unconfirmed deliveries** shows revisions with a failed publication attempt and no local receipt after they leave the active PR list, including merged PRs. Overview flags them for 24 hours. Jobs keeps older records in an expandable section. Each entry opens the PR so you can check the exact revision. A lost response can mean GitHub accepted the review. These records never add pending work, request another review or offer an override. Current retrying jobs stay in Pending and exhausted attempts on eligible heads stay in Needs attention.

In **Jobs → Owner override → Choose holds…**, select individual alerts or **Select all**, then **Review selection…**. Check the listed commits before confirming. The app rechecks each selected review separately. A changed commit needs a fresh decision. Newly arriving alerts stay unselected. Alerts without an eligible local action still need individual inspection.

An override closes a local alert only. It cannot release withheld content, approve a GitHub PR, create a receipt or count as a completed review. Use **Jobs → Local overrides → Undo override** to restore an alert, even after it leaves Recent.

For an incomplete or interrupted review, **Acknowledge this revision** beside **Inspect** verifies the open PR and full commit on GitHub and dismisses the alert only on this machine. A different commit or a later failed attempt has its own alert. After the job leaves Recent, use the job ID and updated time from `cuttlecouncil result my-app 42` with `cuttlecouncil restore-attention JOB_ID UPDATED confirm`. The corresponding CLI action is `cuttlecouncil acknowledge JOB_ID UPDATED confirm`.

At each poll with eligible failures, the supervisor asks GitHub for the latest decisive reviews by people with write access. A non-author GitHub user’s approval on that exact head moves the job to Recent as **Human approved · Council incomplete**. Bot reviews, comments and approvals on older commits do not count. Any outstanding writer request for changes keeps the alert. A dismissed or superseded approval, unavailable or truncated results, or a poll older than three minutes restores the alert unless you acknowledged it locally. GitHub user accounts are a proxy for human reviewers. Software operating under a person's account cannot be distinguished from that person.

Both actions leave the failed review and its diagnostics intact. Neither creates a Council receipt, changes a merge requirement, spends model quota, retries a review or hides a security or inspection hold. You can still inspect the job and request an eligible retry. The local record in `acknowledgments/` stores a fingerprint of the job and repository. The poll stores only matching fingerprints in `health.json`.

Active clocks show elapsed time in the current phase. Completed clocks include queue and review time. Segments show the current planned pass, including the role and chunk in Jobs. CI grace waits for a later successful poll and a free slot. Each healthy discovery poll refreshes the six-job budget, counting active workers. After eight refreshes the batch drains before the next timer invocation. Publishing, quota waits and GitHub poll waits have separate labels.

The panel reads a local snapshot every five seconds while open. It omits prompts, findings, scanner matches and filenames. Quitting the app leaves the supervisor running.

### Help, About and updates

The info button in the Mac panel shows the installed version, field guide, setup instructions, GitHub Discussions and release notes. **Check for updates** queries GitHub using the local GitHub CLI only when requested. Read the release notes, then use **Review update…** to see the full commit before deciding whether to install it.

**Install and reopen** executes code from the official release on your account, including its tests and build script. Proceed only if you trust that release. The updater expects a standard installation in `~/Applications/CuttleCouncil.app`, a matching installed supervisor, the same volume for both, Python 3.12+, Git, GitHub CLI and Swift command line tools. Use the [manual upgrade](#troubleshooting-and-maintenance) on Linux, custom installations or when upgrading from earlier versions without an updater.

The updater accepts newer stable `vMAJOR.MINOR.PATCH` releases with lightweight tags pointing to GitHub-verified commits in the history of the official main branch. It fetches into a temporary checkout, matches the commit you confirmed, runs offline tests, builds the app and verifies the local ad hoc signature. The release is checked again before activation. Updates wait for the supervisor lock, which can take several minutes during a batch. The app reopens on success.

The runtime and app are backed up under `~/.local/share/pr-supervisor/backups/`. An activation error restores the previous files. A crash or power loss can interrupt this process. Keep your source checkout available for a manual reinstall. The updater leaves settings, jobs, launcher, service schedule and your source checkout alone. Signature verification on GitHub and a local ad hoc signature do not establish an Apple Developer ID or notarization. See [update trust](../SECURITY.md#source-updates).

## Provider cooldowns

Run `cuttlecouncil quota` to see when an adapter can retry. A failed review shows its elapsed time and a short reason in the terminal and desktop views. For a timeout, check the patch size and CLI responsiveness. Claude timeouts say whether the model was mid-response (a slow answer) or had not responded (a hung or retrying call), and whether output stopped entirely (stalled). “Usage limit reported” means the provider itself rejected the call. “Provider service error” means a transient failure unrelated to your plan. For a malformed response or a rejected finding, check your CLI version and model selection. For an I/O error, check that the service can run the CLI. A CLI rejection can also mean sign-in or plan access needs attention.

Each attempt also adds one line to `YYYY-MM-DD.outcomes` in the state folder with the provider, prompt size, effort, elapsed seconds and the same label. These labels omit exception text and provider output. Claude can keep reviewing after a measured warning while all reported windows are above your reserve and the CLI explicitly reports that usage credits are disabled and unused. A warning with missing or conflicting data still puts Claude on hold. Rejections, credit requirements, overage and reserve holds take precedence over a generic failure. Upgrades preserve existing holds because older versions stored the same reason for warnings and rejections. The router still tries another eligible subscription when possible.

## GitHub review delivery during rate limits

The supervisor normally uses GitHub REST for the signed-in user, PR details, review receipts, check runs and submitting reviews. When GitHub explicitly rejects a request because the [primary REST core limit](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api) is exhausted, the process uses GraphQL through the same GitHub CLI login for those operations until the reported reset. It starts receipt pagination over, checks the author, repository and exact head again and preserves verified inline comments when available. The fallback cannot approve or merge a PR.

A secondary rate limit, a permission error, a timeout or an ambiguous write does not trigger a second submission. Incomplete GraphQL data cannot authorize posting. Publication failures follow the usual pending-post retry schedule, which checks for an existing receipt before sending. Release verification and artifact downloads still require REST. There is no new token, provider login or model call.

## Troubleshooting and maintenance

| Symptom | What to check |
| --- | --- |
| No jobs | Check `gh auth status`, origin casing, author, head, draft and fork state. A baseline waits for the next commit. |
| Waiting | Check `quota` for a reserve, unknown CLI login or cooldown. Waiting jobs retry in about ten minutes. |
| Incomplete | Use `show JOB_ID`. Inspect Gitleaks locally, the patch size, Git fetch access and CLI versions. Fix the cause before `retry JOB_ID`. |
| Interrupted | Automatic recovery was unavailable or already used. Inspect the job and check for a receipt before retrying. |
| Stale poll | Check the timer, logs and sleep state. A long review may keep the worker busy. |
| CLI works only in Terminal | Re-run setup after changing PATH, Python, Node or CLI versions. Check keyring access from your desktop session. |
| Duplicate reviews from another bot | Check hosted review settings and dedicated review workflows. Keep regular GitHub test workflows enabled. |

To upgrade from a checkout, pause, run `git pull --ff-only`, inspect changes, run the offline tests and run `python3 -I supervisor.py setup` again. Resume when ready. Add more clones by passing paths to setup. To unregister a clone, pause and remove its matching entries in `repos` and `slugs` in `~/.local/share/pr-supervisor/settings.json`, then resume.

### Stop or uninstall

Pause first. On macOS quit the menu app and run the following.

~~~sh
launchctl bootout "gui/$(id -u)/local.pr-supervisor"
mv ~/Library/LaunchAgents/local.pr-supervisor.plist ~/.local/share/pr-supervisor/
~~~

On Linux use the following.

~~~sh
systemctl --user disable --now cuttlecouncil.timer
systemctl --user stop cuttlecouncil.service
mv ~/.config/systemd/user/cuttlecouncil.{service,timer} ~/.local/share/pr-supervisor/
systemctl --user daemon-reload
~~~

On macOS, turn off **Open at Login** in the app before removing it. If approval is pending, choose **Remove Login Item**. Remove the Waybar module if installed. After stopping the timer, you can remove `~/.local/bin/cuttlecouncil` and the optional app. Review the private job history and caches under `~/.local/share/pr-supervisor` before deleting that directory. Removing local files leaves GitHub comments and vendor logins intact.

### Inspect a withheld review

For a scanner detection before any reviewer call, even when the scanner omits the rule or line details, the owner can close the local alert with **Inspect → Waive review… → Waive this revision**. The supervisor verifies the current open PR, owner and exact head and checks all review pages for an existing receipt. The job remains on security hold and incomplete. No content is released, no provider is called, and no GitHub approval, grade or receipt is created. A changed job or commit needs its own decision. **Jobs → Local overrides → Undo override** restores the alert.

An unavailable or failed scanner still requires investigation. A local waiver is reversible and private. Where a repository recognizes a separate operator attestation, publishing one requires explicit authorization for the exact PR and revision. It records the operator decision independently of this local alert. Undoing a local waiver has no effect on GitHub.

Use `cuttlecouncil result REPO NUMBER` to check `waived`, the job ID and update time. The equivalent commands are `cuttlecouncil waive-hold JOB_ID UPDATED confirm` and `cuttlecouncil restore-hold JOB_ID UPDATED confirm`. The private `waivers/` record contains the job and repository fingerprint and decision time. The ordinary acknowledgment command cannot waive a hold.

Run `cuttlecouncil inspect JOB_ID` for local hold metadata. The first scanner finding includes its rule, line in the scanner input and filename when available. The command omits matched text. A `security_hold` stops review or publication. Scanner errors also block review. Fix the cause before manually retrying.

Supported source names such as `secret_store.go`, `credentials.ts` and `rotate-secrets.sh` trigger extra local scans. The service reads each committed version where present without running the script and scans the entire patch. If those pass, the review continues automatically with normal prompt scans. The next eligible batch requeues older inspection requests for the same checks. Existing hard holds stay withheld. The same scans apply to non-hidden Markdown files under `docs/` with names like `secret-reference.md`. For an older hold caused solely by such a Markdown filename before any reviewer call, check the current job with `cuttlecouncil result REPO NUMBER`. Run `cuttlecouncil retry-current JOB_ID UPDATED confirm` once to repeat the scans. This does not approve content. For a prior shell filename block, verify the exact current revision and repeat the local checks before retrying. Credential files, scanner findings and scanner errors still block review.

A newly added frontend settings file may qualify for [verified local redaction](../SECURITY.md#verified-frontend-settings). Only independently verified settings can be pinned. CC withholds the corresponding rows, including exact duplicates in scanner rules, and rechecks the entire patch. For a previously held revision, verify the current open head, absence of a receipt and absence of reviewer calls before running `cuttlecouncil retry JOB_ID` once on the supervisor host. A local waiver alone cannot authorize release.

### Automatic restart recovery

After a restart the next supervisor batch detects reviews left running without a worker. Each ordinary review can recover once per commit without approval. **Retry queued for verification** means the supervisor is waiting to confirm the current PR author, repository, open state, exact commit and absence of a matching receipt. A pause or a temporary GitHub outage delays recovery. A newer commit supersedes the abandoned review.

Recovery runs the normal planning, scans and evidence checks again using the current base. It can use subscription calls and post under your existing settings. It preserves the provider reserve, spent retry budgets and the separate menu retry. It does not enable paid credits. A second interruption of the same commit stops for inspection.

Existing interrupted and acknowledged records stay in history. Holds, previous source approvals, operator retries and completed reviews are excluded. Pending publication continues through the existing delivery path without another review.

### Clear a backlog

Use `cuttlecouncil queue` to see queued jobs in scheduling order. The supervisor prioritizes due publication, aged jobs and confirmed operator retries, then merge-ready PRs and smaller changes. After ten minutes waiting, a job competes by arrival time. A successful poll retires obsolete queued revisions even during a batch. The local history stays available.

Run `cuttlecouncil drain on` to overlap one extra job's preparation and delivery with model work. Check `cuttlecouncil status` for the setting. Use `cuttlecouncil drain off` to return to normal. Both changes apply to the next batch and persist across restarts. Drain mode can use the remaining subscription allowance faster. It preserves provider limits, reserve, cooldowns, scanning, evidence validation and posting settings. It never enables purchasing or paid fallback.

### Parallel review passes

When a single revision has several planned roles, the supervisor can run up to three independent passes on the same chunk at once. Each has a separate temporary directory. The Jobs view shows the most recent activity. CLI time adds up the calls and can exceed wall time. As more PRs become active, subsequent chunks use one pass at a time to share capacity across revisions.

There is still only one live call per provider family across the batch. Primary passes require distinct providers, including cached responses. If unused families are unavailable, a different eligible reviewer already assigned to the chunk can verify a failed citation. One evidence retry is shared across the entire head. An independent abstention can produce a labeled partial report only when every chunk has verified coverage and other passes supplied verified findings. Invalid locations and failed scans still stop the review. Findings are combined in plan order after all passes settle.

### Daily triage in the Mac app

An exclamation bubble in the menu bar means a review needs attention. Select **Jobs → Needs attention → Inspect**. Ordinary cards open the PR. Inspection shows the exact revision and guidance without starting a model. For a hold, **Reveal local scanner details** can display private paths and rule metadata on this screen. Review path strings as untrusted data. Use `cuttlecouncil inspect JOB_ID` for the full list. Neither action releases the hold.

**Run read-only diagnosis** checks GitHub and the local job. For a legacy filename hold it checks the pinned merge base, reruns the existing local scanner over the flagged source versions where present and the patch, and reports a count and outcome. A hard hold stays withheld. Diagnosis does not queue work. The diagnosis checks for an existing receipt and rejects stale or ambiguous jobs.

**Agent handoff** previews a request to run `~/.local/bin/cuttlecouncil diagnose PR_NUMBER FULL_HEAD_SHA` on this host. For blocked jobs the agent should use only this command and its sanitized output, then explain what actually happened, any decision you face and its recommendation. The command never calls a model, sends source, queues work, edits files or posts. Do not give a remote agent held content. Open a fresh session outside your repository if your CLI automatically reads workspace context.

For a current review in **Recent** with posted findings, choose **Fix findings… → Agent handoff → Copy repair prompt**. Sending this prompt authorizes the receiving CLI to read code, test confirmed fixes and push to the existing PR. Use a trusted CLI and the matching clone. The diagnostic returns the repository and review ID only after verifying the receipt on that revision. The agent must match the PR and head again before pushing. It should leave unrelated work intact and avoid changes if it cannot confirm a defect. A new push goes through the normal review process.

The clipboard may sync across devices. Prompts contain the PR number, full commit ID, status and instructions. They omit repository names, filenames, code and findings. Copying never launches an agent. CLI access and usage after you send the prompt are outside the scheduler. Prompt instructions are not a sandbox.

For an incomplete or interrupted job, **Retry… → Queue once** asks for a new review of that head. This can use several subscription calls and publish on GitHub. A fresh review cannot validate the original failed citations. The extra evidence retry budget stays spent. When a batch is busy the supervisor saves your confirmation locally, once per revision. **Retry queued for verification** means you can close the app. The next batch checks that the job, settings, current author and commit still match. Drain mode can also check saved retries on a fresh poll during a busy batch. It drops stale requests, declines drafts, forks and already delivered heads, and keeps requests through a pause or temporary GitHub outage. `cuttlecouncil result my-app 42` reports `retry_pending: true` while a confirmation is waiting. Do not submit it again. Requeueing preserves normal scans, quota policy and cache checks. There is one menu retry per head. An existing receipt, a hold, a previous source approval or a delivery failure requires separate inspection. GitHub can change after a check, so the timer and publisher still apply their usual guards.

### Automatic large reviews

On the first attempt the supervisor accepts up to 3,000,000 raw patch bytes and 36 numbered chunks. This applies to both Jev and heuristic planning. No confirmation is needed and your one operator retry remains available for other eligible failures. The supervisor checks the full patch size even when a follow-up selects fewer files. It counts chunks after numbering the selected patch.

Large reviews can use several subscription calls per chunk. The usual provider reserves, scans, evidence checks and posting rules still apply. Automatic sizing does not enable paid credits. If either limit is exceeded, CC stops before reviewer dispatch. Split the PR and push a smaller revision. Retrying the same patch cannot raise these limits.

The local `plan` preview keeps its 1,000,000-byte limit. Older jobs that already stopped at the old limits stay in history. For a still-open affected revision, check `cuttlecouncil result REPO NUMBER` and use the ordinary retry if eligible. Existing `retry-large` confirmations remain tied to the original job and settings.

## Local review evidence

See [committed context and optional trusted LCOV reports](context.md). Line evidence can guide test probes. It does not reduce production review scope.
