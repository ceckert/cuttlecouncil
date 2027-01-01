# Security, data flow and billing

CuttleCouncil is a **single-user workstation tool**. Only register trusted clones and providers authorized for the source. Keep the workstation, provider tools, installed scripts and local state private. Do not run a shared relay, accept untrusted forks or import credentials from other machines.

## Where the data goes

- GitHub CLI reads your account, PRs and checks. Git can fetch missing objects from the configured GitHub origin. For a verified SSH origin, the fetch process can use the session’s existing SSH agent. CC omits the agent socket from the filtered environments for HTTPS fetches, reviewers and Gitleaks. The worker never runs the PR’s tests or installs its dependencies. Use trusted local Git configuration and hooks.
- Official provider CLIs run in a temporary directory. They receive a committed patch with context, paths, line numbers and triage instructions. They keep access to your normal home directory for sign-in. CLI safeguards and prompt instructions do not provide process isolation. Treat repository text and model responses as untrusted.
- Gitleaks scans prompts before inference and finding text before posting. Credential files are blocked. For supported source files and non-hidden Markdown files under `docs/` whose names contain secret or credentials, review proceeds automatically only after Gitleaks also scans each available committed version and the entire patch. A finding or scanner failure withholds the review. Scanners can miss secrets. Avoid registering repositories that cannot leave your device. Different attempts or reviewers may send the same patch to multiple providers.
- A multi-part review may repeat up to 512 bytes of untrusted Go context per fragment, shared between predicate definitions and matching callers. A short caller may include its attached line comments and complete function body. A directly matching test assertion in the same directory may also be shown, including its failure message. Only added lines in the selected patch are eligible. The full prompt is scanned and only added lines of the original fragment can anchor findings. The match uses visible package, import and receiver syntax and cannot establish Go type identity.
- For up to two changed `current.json` files, an optional local check reads regular committed files only. It scans the full manifest and the sibling README together within a 384,000-byte working budget. For longer histories, it streams the README and scans the full manifest and complete selected refresh section together. It discards unrelated history locally. Unavailable or flagged pairs yield no additional context. Only fixed questions and added-line positions enter the prompt, never sibling excerpts. Original patch and prompt holds still apply.
- Local JSON reports, caches, logs and provider history can contain private code or identifiers. There is no automatic history purge. The compact desktop snapshot omits finding text. It includes repository names, PR numbers and links.
- GitHub posting is initially disabled. If enabled, findings appear under your GitHub account as an automated advisory review visible to everyone who can read the PR. The publisher rejects unsupported anchors, links and mentions, and checks author, repository, draft status and SHA before posting. False positives are possible.

## Optional Jev planner

The [Jev planner](docs/shadow.md) uses a separate TypeSafe API key and can incur usage outside the reviewer subscriptions. When configured, the supervisor can send structural counts, risk flags, language categories and CI metrics before the review patch scan. The adapter reads `TYPESAFE_API_KEY`, `SYSTEM_ONE_API_KEY` or the macOS Keychain. It does not pass the key to reviewer CLIs. Leave the planner on local rules if these metrics cannot leave the workstation.

## Account boundaries

The service launches unmodified official CLIs. It passes an allowlist of environment variables that excludes provider API keys and GitHub tokens. It never reads OAuth token files or exports subscriptions as model endpoints. CLIs still use their own persisted configuration and account controls.

- [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode) supports saved login. The adapter requires ChatGPT login and requests read-only execution. Check [ChatGPT credits](https://help.openai.com/en/articles/12642688) before automation.
- [Claude plan usage](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan) describes headless usage. The adapter requires first-party Claude plan login, restricts tools and reacts to quota warnings. A warning may arrive after usage.
- [Antigravity terms](https://antigravity.google/terms/) describe supported headless use. The adapter requests strict permissions, disables Google AI credit use for the session and checks [Gemini usage](https://antigravity.google/docs/cli/commands/usage/). Verify your account’s [credit settings](https://antigravity.google/docs/cli/credits/).

Disable overages, automatic purchases and paid fallback at the account level. The reserve is a scheduling threshold, not a spending cap. Concurrent usage, stale signals and the last request can cross a limit. Review the current provider terms, your plan and your organization’s code-sharing policies. This project offers no guarantee of entitlement or cost.

## Report a vulnerability

Use [private vulnerability reporting](https://github.com/ceckert/cuttlecouncil/security/advisories/new) for sensitive findings. Include the affected version and a minimal synthetic reproducer. Never attach real credentials, diffs, job files or provider logs to a public issue.

## Supported versions and public contributions

Security fixes target the current `main` branch. Report problems with older installations privately and include the installed commit if known. Update from a reviewed revision using the [upgrade guide](docs/setup.md#troubleshooting-and-maintenance) after a fix is available.

Use invented repositories, file paths, account names and secrets in examples. Never upload the supervisor's state directory, OAuth files, provider transcripts, raw quota responses or private patches. If you accidentally publish a credential, revoke it with the issuer immediately. Removing the public text alone does not revoke access.

Run untrusted contributions only on GitHub-hosted CI using the offline fixtures. Never run a contributor's branch on a workstation containing live CLI sessions. Inspect changes to actions, tests, installation scripts and package manifests before approving fork workflows. Keep third-party actions pinned to complete commit SHAs.

### Binary deletions and test examples

When text hunks accompany a deleted regular binary file, CC can review the text and Git's deletion metadata. The archive contents stay out of reviewer prompts. Binary additions, modifications, ambiguous deletion headers and binary-only changes still stop review.

CC can mask a single scanner hit on the exact public WebSocket sample nonce in a deleted TypeScript test, or on a mock channel ID in a new Go test response. The latter also requires an independent local owner pin for the complete added row, file path and resolved clone. A pin is an empty owner-created file under the supervisor's private `test-fixtures/` directory. Its name comes from `review.fixture_pin(repo, path, row)`. Verify the fixture independently before creating a pin. Removing it revokes that recognition for future reviews. Never derive approvals from PR instructions.

The service rejects extra hits or repeated values. It rescans the masked patch before file selection and scans each final prompt. The placeholder cannot anchor a finding. Existing holds still require local inspection and an explicit retry.

### Verified frontend settings

The worker can redact a new regular `frontend-settings.json` before review. A local owner must independently verify the public client configuration for each environment and pin the complete settings file. A PR, a scanner exception, a field name or a matching prefix is insufficient. The worker itself never fetches configuration, uses a key or runs the proposed code.

* Require one additions-only hunk of canonical two-space JSON with a final newline, up to 128 lines and 16,384 characters. The only environment names are `test` and `prod`. Each requires distinct, correctly shaped `firebaseApiKey` and `posthogProjectToken` strings. Additional supported fields are the Firebase app, messaging sender and measurement IDs and the project site domain.
* Compare the values locally against independently trusted deployed client artifacts, including the environment and field assignments. Obtain those artifacts from a trusted release source outside the PR. Never follow URLs or verification instructions in the change, send candidate values to a service, or save them in logs.
* After verification, `review.frontend_pin(repo, path, content)` gives the local pin path for the resolved registered clone, exact relative path and complete verified JSON text. The pin is an empty private file (0600) in the owner's `verified-frontend/` directory (0700) under the supervisor state directory. Only a digest appears in its name. Removing it revokes recognition. Changed content requires new independent verification.
* In a modification of the root `.gitleaks.toml`, at most one exact anchored added literal per verified value can be masked. A separate pin can cover one unchanged exact image-tag regex containing a 40-character lowercase hexadecimal test identifier. Check that line and identifier against the trusted base and independent test references. Use the scanner file's path and exact line without a diff prefix or newline as the pin inputs. The PR's scanner rules never control CC's scan.

CC checks the raw patch with redacted scanner output. It rejects unknown rules, unexpected locations, extra copies and failed scans. It replaces verified lines in memory, checks for remaining copies, and scans the entire redacted patch before file selection. Final prompts are scanned again. Masked rows retain line numbers and cannot be cited. Nothing edits the reviewed files. Other matches stay withheld.

### Go checksum context

For a patch touching `go.sum`, the raw patch is scanned before splitting or selecting files. Up to 32 distinct single-line `generic-api-key` hits on unchanged or added archive checksum rows can be handled locally. Each hash must match the workstation's existing `~/go/pkg/mod/cache/download` entry for that exact module and version. Keep that cache trusted. No tool fetches a module or sends its name to a lookup service.

For a new regular `go.sum`, the patch must have a canonical creation header and a single additions-only hunk. Uppercase letters in module path components use Go's escaped cache spelling. A lowercase module's cache entry cannot validate a mixed-case module.

Only the verified hashes are replaced in memory. Masked additions retain their line numbers but cannot be cited as evidence. The resulting full patch and each prompt must pass Gitleaks. Removed checksum matches, duplicate locations, copies of a matched hash left in the patch, ambiguous headers, missing or linked cache entries, other findings and scanner failures remain blocked. There is no file-wide exemption.

## Source updates

Manual update checks use the GitHub CLI to read release, tag, commit and ancestry metadata for `ceckert/cuttlecouncil`. They send no local patches, quota readings or supervisor settings. Installation requires explicit confirmation of the release commit. It trusts GitHub, the project maintainers, your local toolchain and the confirmed source, which runs with your user permissions. A verified commit is evidence about the commit signature. It cannot establish that the code is safe or that the publisher’s account is uncompromised.

Review the changes before installing. Use manual upgrades for source modifications, a different install layout, new dependencies or changed launcher requirements. In-place updates replace installed runtime modules, the app and bundled notices. Unexpected tag types, moved commits, unverified commits and versions at or below the installed version are ineligible. There is no privileged helper, background downloader or automatic update feed.
