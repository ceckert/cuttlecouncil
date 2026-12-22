# Welcome to the council

Pick a small, reproducible improvement. Documentation fixes and platform reports are welcome. Good first contributions include test naming conventions from another language, synthetic CI coverage fixtures, and Waybar styling for another theme.

## Run the suite

~~~sh
git clone https://github.com/ceckert/cuttlecouncil.git
cd cuttlecouncil
python3 -IB -m unittest discover -v
~~~

Python 3.12+ and Git are enough. The tests use temporary repositories, fake executables and mocked scheduling. No account, model subscription or live posting is needed. On macOS, `sh macos/build.sh` compiles and checks the optional app with the Swift toolchain.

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
