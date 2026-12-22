<p align="center">
  <img src="docs/quill.png" width="210" alt="Quill the cuttlefish inspecting a pull request with a magnifying glass">
</p>
<h1 align="center">CuttleCouncil</h1>
<p align="center"><strong>A little council for your pull requests.</strong><br>
One reviewer for a typo. Three for a payment migration. You still get the last word.</p>

<p align="center">
  <a href="https://github.com/ceckert/cuttlecouncil/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/ceckert/cuttlecouncil/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-008e86"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-315a82">
  <a href="docs/setup.md"><img alt="macOS and Linux" src="https://img.shields.io/badge/macOS_%C2%B7_Linux-Omarchy-f08a35"></a>
</p>
<p align="center"><a href="#try-it">Quick start</a> · <a href="docs/setup.md">Mac & Linux guide</a> · <a href="docs/design.md">Routing</a> · <a href="SECURITY.md">Privacy</a> · <a href="CONTRIBUTING.md">Contribute</a></p>

CuttleCouncil watches **your open, non-draft, same-repository GitHub PRs** from a workstation. It reads the committed patch and GitHub check results, decides how much scrutiny the change deserves, and delegates to the official Codex, Claude Code or Antigravity CLI. Use any one, two, or all three.

GitHub Actions keeps running your tests. The local supervisor never checks out a PR or runs its test suite. By default findings stay on your computer. Turn on posting to leave **one advisory review per revision** with inline comments on added lines. Clean revisions are silent by default. No automatic approvals or merges.

> **Local orchestration, remote models.** Your selected providers receive patch content. Reviews use account quota. Disable paid overages and automatic credit purchases with each provider before unattended use. No software here can guarantee a zero bill. [Check the boundaries first.](SECURITY.md)

Pushing a follow-up? Run `cuttlecouncil plan my-app 42` for a no-model preview. Optional [incremental reviews](docs/setup.md#follow-up-reviews) revisit changed files and files with prior findings. GitHub receipts show the reviewed scope. Full reviews remain the default.

## Meet Quill

Quill is the cuttlefish in charge of calling the council. Here is what a busy afternoon might look like.

| Change | Review plan when quota permits |
| --- | --- |
| Fix a README command | One short pass, Gemini Helium Medium preferred |
| Change a parser with incomplete test evidence | One medium pass, weighted by available quota |
| Change tenant permissions | Two independent passes on behavior and regressions or resilience |
| Rewrite a billing transaction across 15 files and remove assertions | Three independent passes on correctness, regression cases and failure recovery |

Independent PRs can run concurrently, with at most one active review per provider and one combined receipt per revision. The planner is deterministic. It reports **why** it picked a depth, what CI reported, and which roles it requested. It treats missing coverage as unknown. The router prefers different providers for different roles and respects a configurable reserve on measured limits. [See the thresholds and limits.](docs/design.md)

## Try it

Install Git, GitHub CLI, Gitleaks and Python 3.12 or newer. Sign into GitHub and at least one supported model CLI using its own subscription login. [Full prerequisites and authentication](docs/setup.md).

~~~sh
git clone https://github.com/ceckert/cuttlecouncil.git
cd cuttlecouncil
python3 -IB -m unittest discover
~~~

Those tests use temporary repositories and fake CLIs. You can try them without accounts. For a real setup, replace the path with a trusted local clone you own.

~~~sh
python3 -I supervisor.py setup ~/src/my-app
export PATH="$HOME/.local/bin:$PATH"
cuttlecouncil providers codex       # or claude, agy, or a space-separated mix
cuttlecouncil doctor
cuttlecouncil quota
cuttlecouncil plan my-app 42       # use your open PR number, no model call
~~~

Choose how to start. **seed** skips existing revisions. **tick** reviews eligible revisions including the backlog. Running **service** starts a user timer on macOS or systemd Linux. The timer checks roughly every two minutes while your session is running.

~~~sh
cuttlecouncil seed
cuttlecouncil service
cuttlecouncil dashboard
~~~

After your next push, inspect the result with `cuttlecouncil latest`. When you are comfortable with the output, `cuttlecouncil posting on` enables inline GitHub comments for future work. Use `cuttlecouncil pause` to stop taking work and `cuttlecouncil resume` to continue.

## Did the latest commit get reviewed?

Run `cuttlecouncil result my-app 42`. It looks up the current GitHub head and returns the matching local status as JSON. A prior revision’s clean result cannot satisfy a new push. The optional [agent skill](skills/cuttlecouncil/SKILL.md) helps assistants check this before requesting another review.

With posting enabled, `cuttlecouncil receipts on` adds a short advisory review to clean revisions. It includes the commit and providers so collaborators can see the review finished. Use `cuttlecouncil receipts off` to return to findings only.

If an extra reviewer was unavailable, GitHub reviews and desktop summaries show **Partial review** with the completed pass count and skipped roles. Counts include one pass per role per patch chunk. For example, a two-chunk review with three planned roles and one skipped pass reports 5/6. Inspect `cuttlecouncil result my-app 42` for the skipped chunks before deciding whether more review is needed.

## At a glance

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

## A little gift for Clawmas 🦑

Built for solo maintainers with more PRs than spare evenings. Inspired by [CodexBar](https://github.com/steipete/CodexBar)’s glanceable quota windows and reset times. Quill is an original AI-generated mascot.

Have a weird test layout, a provider quota fixture, or an Omarchy setup to share? [Start here](CONTRIBUTING.md). [MIT licensed](LICENSE).

For help, visit [Discussions](https://github.com/ceckert/cuttlecouncil/discussions). Please follow the [code of conduct](CODE_OF_CONDUCT.md), [sign off your contributions](CONTRIBUTING.md#community-and-licensing) and [report vulnerabilities privately](SECURITY.md#report-a-vulnerability). See [third-party notices](THIRD_PARTY_NOTICES.md).
