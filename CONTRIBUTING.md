# Welcome to the council

Pick a small, reproducible improvement. Documentation fixes and platform reports are welcome. Good first contributions include test naming conventions from another language, synthetic CI coverage fixtures, and Waybar styling for another theme.

## Run the suite

~~~sh
git clone https://github.com/ceckert/cuttlecouncil.git
cd cuttlecouncil
python3 -IB -m unittest discover -v
~~~

Python 3.12+ and Git are enough. The tests use temporary repositories, fake executables and mocked scheduling. No account, model subscription or live posting is needed. On macOS, `sh macos/build.sh` compiles and checks the optional app with the Swift toolchain.

## First contribution

Run `python3 -IB demo.py --coverage 79` and again with 80. Follow the change in planned roles into `planner.assess`. To teach the planner a test layout, add a synthetic path to [test_planner.py](test_planner.py) and a similar production filename that must stay classified as code. Make the smallest change that passes both cases. Run `python3 -IB -m unittest discover -p test_planner.py` and then the full suite.

For a documentation contribution, try the [workstation guide](docs/setup.md) on a clean Mac or Linux user account. Describe the first confusing step and the wording that would have helped. Keep account details and private repository names out of the report.

## Where to work

| Area | Files |
| --- | --- |
| Queue, commands and installation | `supervisor.py`, `services.py` |
| Patch preparation and official CLI adapters | `review.py` |
| Depth, roles and quota selection | `planner.py`, `routing.py` |
| Inline review validation and delivery | `publish.py` |
| Desktop and terminal status | `dashboard.py`, `macos/CuttleCouncil.swift` |

Read the [design notes](docs/design.md) and [security boundaries](SECURITY.md). For a new provider, document an officially supported headless path, authentication checks, pricing controls, quota semantics, failure behavior and a fake CLI fixture. Avoid direct token access and implicit paid fallback.

## Send a change

1. Fork the repo and create a focused branch.
2. Add a regression fixture with invented names, paths and data. Keep tests offline.
3. Run the suite and update examples if behavior changed.
4. Open a PR with the failure case, what changed, and the platforms you tried. Please flag anything that changes what gets sent to a provider or posted on GitHub.

For support, include OS, Python and CLI versions, expected behavior, and a minimal sanitized example. Leave personal paths, real repository names, prompts and account details out. Follow [private reporting](SECURITY.md#report-a-vulnerability) for sensitive issues.

## Community and licensing

Follow the [code of conduct](CODE_OF_CONDUCT.md). Use [Discussions](https://github.com/ceckert/cuttlecouncil/discussions) for setup and design questions. Share synthetic input and expected output. Send security reports [privately](SECURITY.md#report-a-vulnerability).

Contributions are offered under the [MIT license](LICENSE). Only submit work you have the right to contribute. Identify third-party material and preserve its attribution and license in [third-party notices](THIRD_PARTY_NOTICES.md). Review generated code and tests yourself.

Read the [Developer Certificate of Origin 1.1](https://developercertificate.org/). When you can make that certification, sign off each commit with your own configured name and email.

~~~sh
git commit -s -m "Explain the change"
git log -1 --format=%B
~~~

The `dco` check looks for a `Signed-off-by` trailer on every commit in the PR. A GitHub-provided noreply address is fine. The trailer is a contribution statement, separate from cryptographic commit signing. To correct your own latest unpublished commit, use `git commit --amend --no-edit -s`. Ask before rewriting shared branches or changing someone else's work.

## Maintainer checklist

- Keep CI on GitHub-hosted runners. Review workflow and build changes before approving an external workflow run. Never give a fork a subscription login, a workstation runner or a publishing token.
- Require passing platform checks, DCO and code scanning on the PR head. Resolve conversations and check the actual diff. Advisory model reviews do not authorize a merge.
- Use a signed-off squash commit when merging. Retain the MIT license and applicable notices with source and binary distributions.
