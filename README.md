<p align="center">
  <img src="docs/quill.png" width="148" alt="Quill the cuttlefish inspecting a pull request with a magnifying glass">
</p>
<h1 align="center">CuttleCouncil</h1>
<p align="center"><strong>GitHub PR reviews from the CLIs you already use.</strong><br>
Run the supervisor on your Mac or Linux workstation. Keep CI on GitHub.</p>

<p align="center">
  <a href="https://github.com/ceckert/cuttlecouncil/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/ceckert/cuttlecouncil/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-008e86"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-315a82">
  <a href="docs/setup.md"><img alt="macOS and Linux" src="https://img.shields.io/badge/macOS_%C2%B7_Linux-Omarchy-f08a35"></a>
</p>
<p align="center"><a href="#offline-demo">Offline demo</a> · <a href="#try-it">Setup</a> · <a href="docs/setup.md">Mac & Linux guide</a> · <a href="docs/field-guide.md">Field guide</a> · <a href="docs/design.md">Routing</a> · <a href="SECURITY.md">Privacy</a> · <a href="CONTRIBUTING.md">Contribute</a></p>

CuttleCouncil watches your own pull requests and routes reviews through **Codex, Claude Code or Gemini via the Antigravity CLI** using your signed-in subscriptions. Start with one provider. Add others for independent perspectives on higher-risk changes.

A typo might get one pass. A refund change with thin test coverage might get three. When you enable posting, the council combines its findings into **one advisory review per commit**. Optional clean receipts tell you and your coding agents when the latest revision is done. You decide what to merge.

> **Local orchestration, remote models.** Your selected providers receive patch content. Reviews use account quota. Disable paid overages and automatic credit purchases with each provider before unattended use. No software here can guarantee a zero bill. [Check the boundaries first.](SECURITY.md)

## Offline demo

Try the real planner with synthetic PRs. All you need after cloning is Python 3.12+. The demo runs without a GitHub login, model CLI or background service. Windows users can run `python -IB demo.py` in PowerShell. For the supervisor use [Linux inside WSL2](docs/setup.md#windows-and-wsl2).

~~~sh
git clone https://github.com/ceckert/cuttlecouncil.git
cd cuttlecouncil
python3 -IB demo.py
~~~

| Sample change | Planned passes |
| --- | --- |
| Fix a README typo | Correctness |
| Change refund logic, 94% patch coverage | Correctness + regression |
| Same refund change, 65% patch coverage | Correctness + regression + resilience |

Try `python3 -IB demo.py --coverage 79`, then change 79 to 80. The [planner](docs/design.md#planner) scores reported patch coverage alongside risk, size and test changes. Missing coverage counts as unknown.

If the third provider is unavailable, the review tells you what was skipped.

> Partial review · 2/3 passes completed · skipped resilience

## Learn from reviews

Start in **Jobs** to see the reason for each plan. **Performance** separates completed passes from measured precision and recall. In **Routing**, inspect a claim locally, record a grade or audit a clean pass. Models with no verified evidence have no accuracy score.

- [Workstation upgrade](docs/upgrade-v03.md) and [menu guide](docs/learning-menu.md)
- [Local code context and trusted coverage](docs/context.md) and [optional Jev planner](docs/shadow.md)
- [Grade outcomes](docs/feedback.md), [replay paired examples](docs/evaluation.md) and [compare policies](docs/policy.md)
- [Architecture](docs/specs/REVIEW-INTELLIGENCE.md), [delivery log](docs/specs/DELIVERY.md) and [Octogee worker handoff](AGENTS.md)

[Repair agents](docs/feedback.md#automatic-repair-feedback) can automatically submit matched failing and passing test results for a finding. The local ledger counts a repeated proof once and preserves owner corrections.

Run `cuttlecouncil evaluate report 100` to compare recent review times, skipped roles, calls and grades. The default planner uses local rules. The optional Jev planner sends structural metrics to TypeSafe and can change live depth and roles. Promoting a benchmark candidate changes only the private comparison baseline.

## Meet Quill

Quill, the cuttlefish in the menu bar, keeps track of work while you code.

1. **Discover.** Poll your own open, non-draft PRs from the same repository. Read committed changes and GitHub check results without checking out the PR or running its code.
2. **Review.** Scan the patch, split large diffs into reviewable chunks and choose available providers for each role. Check finding excerpts against the added lines they cite.
3. **Report.** Keep results local by default. With posting enabled, recheck the current head before publishing a review. Council opens at most three inline threads per head. After the first receipt, only new or escalated P0/P1 findings qualify. Read the receipt for the rest. Look up the [matching receipt](#did-the-latest-commit-get-reviewed) before asking for more review.

Independent PRs can run concurrently, with at most one active review per provider and one combined receipt per revision. The default planner is deterministic. It reports **why** it picked a depth, what CI reported, and which roles it requested. It treats missing coverage as unknown. The router prefers different providers for different roles and respects a configurable reserve on measured limits. [See the thresholds and limits.](docs/design.md)

## Try it

From the demo checkout, install GitHub CLI, Gitleaks and a supported model CLI. Sign into GitHub and the provider using its own subscription login. Follow the [macOS, Omarchy or Linux setup guide](docs/setup.md) for prerequisites and billing controls.

Replace the path and PR number with your own trusted clone and open PR. The preview reads GitHub metadata and local commits without invoking a model.

~~~sh
python3 -I supervisor.py preflight codex  # offline, select the CLIs you plan to use
python3 -I supervisor.py setup ~/src/my-app
export PATH="$HOME/.local/bin:$PATH"
cuttlecouncil providers codex       # or claude, agy, or a space-separated mix
cuttlecouncil doctor --strict
cuttlecouncil quota
cuttlecouncil plan my-app 42       # use your open PR number, no model call
~~~

Choose how to start. **seed** skips existing revisions. **tick** reviews eligible revisions including the backlog. Running **service** starts a user timer on macOS or systemd Linux. The timer checks roughly every 45 seconds while your session is running.

~~~sh
cuttlecouncil seed
cuttlecouncil service
cuttlecouncil dashboard
~~~

After your next push, inspect the result with `cuttlecouncil latest`. When you are comfortable with the output, `cuttlecouncil posting on` enables GitHub reviews for future work. Use `cuttlecouncil pause` to stop taking work and `cuttlecouncil resume` to continue.

[Automatic feedback](docs/setup.md#automatic-feedback) follows exact revisions through CI and repair. Run `cuttlecouncil feedback trends` to compare review effort and verified outcomes over time. No extra grading is required.

Pushing a follow-up? Optional [incremental reviews](docs/setup.md#follow-up-reviews) revisit changed files and files with prior findings. On large full reviews, the same opt-in can [reuse verified clean results](docs/design.md#verified-reuse-on-full-reviews) for unchanged chunks. GitHub receipts identify the scope and any reused panels. Full reviews remain the default.

## Did the latest commit get reviewed?

Run `cuttlecouncil result my-app 42`. It looks up the current GitHub head and returns the matching local status as JSON. A prior revision’s clean result cannot satisfy a new push. The optional [agent skill](skills/cuttlecouncil/SKILL.md) helps assistants check this before requesting another review.

With posting enabled, `cuttlecouncil receipts on` adds a short advisory review to clean revisions. It includes the commit and providers so collaborators can see the review finished. Use `cuttlecouncil receipts off` to return to findings only.

If an extra reviewer was unavailable, GitHub reviews and desktop summaries show **Partial review** with the completed pass count and skipped roles. Counts include one pass per role per patch chunk. For example, a two-chunk review with three planned roles and one skipped pass reports 5/6. Inspect `cuttlecouncil result my-app 42` for the skipped chunks before deciding whether more review is needed.

## At a glance

[Compare speed, coverage and offline forecasts](docs/workstation.md) across repositories in the Mac app, terminal, Waybar or a private HTML snapshot.

The [field guide](docs/field-guide.md) walks through slow, partial and blocked reviews.

The optional **macOS menu bar app** and **Omarchy Waybar module** share the same local snapshot as the terminal. See quota windows, reset times, cooldowns, active jobs and recent PRs. Each provider shows its last successful review, latest call duration, failure streak and earliest recheck when known. The Mac app links to PRs and offers pause, resume and quota refresh. [Install a companion](docs/setup.md#desktop-companions).

~~~text
CuttleCouncil · idle · 0 pending
8 calls today (UTC) · local only
Last poll 1m ago

Quota snapshot 3m ago
codex                       week  ██████░░░░  60% left  ready  resets in 3d 5h
  Eligible at last check
  Last success 3m ago · Last call 48s
claude · opus                     review timed out (240s)
  Recheck after Fri 15:42:00 UTC (in 2m)
  Last success 1h 12m ago
  1 consecutive failure
agy · gemini-helium-medium  5h    ████████░░  80% left  ready  resets in 45m
  Eligible at last check

kelp #42  findings  high · codex, claude · access control
reef #18  clear     low · agy
~~~

In the Mac app, open **ⓘ → Check for updates** for release notes and an optional local rebuild. [Read how updates work](docs/setup.md#help-about-and-updates) before installing.

## Inspiration

Thank you to [Peter Steinberger](https://github.com/steipete) and the [CodexBar](https://github.com/steipete/CodexBar) contributors. Their menu bar quota windows and reset hints inspired Quill’s dashboard. [Design notes and opportunities to collaborate](docs/design.md#what-we-learned-from-codexbar).

## A little gift for Clawmas 🦑

Built for solo maintainers with more PRs than spare evenings. Quill is an original AI-generated mascot.

**If CuttleCouncil saves you a review round, [star the repo](https://github.com/ceckert/cuttlecouncil) so other maintainers can find it.**

Did the planner pick too many reviewers or too few? [Share a synthetic example](https://github.com/ceckert/cuttlecouncil/discussions) with the file types, approximate change size and expected roles. Want to contribute code? [Try a small offline fixture](CONTRIBUTING.md#first-contribution). [MIT licensed](LICENSE).

For help, visit [Discussions](https://github.com/ceckert/cuttlecouncil/discussions). Please follow the [code of conduct](CODE_OF_CONDUCT.md), [sign off your contributions](CONTRIBUTING.md#community-and-licensing) and [report vulnerabilities privately](SECURITY.md#report-a-vulnerability). See [third-party notices](THIRD_PARTY_NOTICES.md).


---

Built by [Chris Eckert](https://github.com/ceckert) — follow the build on [X (@ceckert)](https://x.com/ceckert) and [LinkedIn](https://www.linkedin.com/in/christophereckert).


