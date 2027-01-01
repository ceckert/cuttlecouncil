# Local context and test evidence

After path checks, the supervisor builds a private `context` record while preparing and scanning reviewer prompts. Inspect the record with `cuttlecouncil show JOB_ID` in a private terminal. The supervisor uses exact line hits to prioritize test probes before the final prompt scan. Late evidence never changes the original review. A context failure leaves evidence unknown. No PR code, tests, hooks, parsers supplied by a project or dependencies run on the workstation.

## Reading the record

The index counts changed lines, hunks and branch-like edits for each directory and language. It finds nearby references to edited Go functions, TypeScript declarations and Terraform resource names, then counts candidate caller files, test files and assertion-like patterns. A test edit in that group is also included. These are local lexical hints. A name match can be coincidental and dynamic calls, cross-directory imports, other modules and tests outside the bounded neighborhood can be missed. A test match or a successful check cannot establish measured coverage.

Only committed regular blobs at the head are considered. The optional index skips sensitive filenames and symlinks even when the patch passes its own scans. Full text for eligible files is scanned together before analysis. A scanner failure drops the optional source index. The result stores counts and a fingerprint, never source, test names or paths. The `indexed` state describes the bounded scan. `partial` means omissions and `unknown` means insufficient evidence. Treat missing counts as unknown. Older jobs have no context.

Limits include 256 changed paths, eight directories, 16 groups, 48 candidate files, and 384,000 source bytes overall. The index uses committed blob sizes to identify changed files and matching test or source siblings that exceed the normal 96,000-byte fragment size. If a larger related file fits the working budget, the index concentrates on changed files and matching siblings, skipping unrelated neighbors. Otherwise it preserves the usual order of nearby tests and source files. A partial index names no unscanned files. Beyond 16 groups the index preserves change totals in one unclassified group. Unsupported or ambiguous patches stay on the regular review path. No local evidence reduces normal review scope.

## Opt in to line coverage

Without trusted configuration, `context.coverage.percent` stays null. To collect it, use an existing trusted GitHub Actions **push** workflow on the same repository. It must test the exact pushed head and publish a single artifact named for the suite. The ZIP must contain only a regular `lcov.info` file with repo-relative `SF` paths, one record per file and unique `DA` line counts. Consolidate multiple LCOV reports inside CI first. Limit the ZIP to 512,000 bytes and its contents to 2,000,000 bytes.

Review the workflow, action versions, dependencies and the way test results are produced. A pinned workflow does not prove that a PR-controlled test runner or report is honest. Use an independently trusted collector. In the registered clone get the audited workflow blob ID with `git rev-parse HEAD:.github/workflows/unit.yml`. Merge a `coverage` entry into the existing private supervisor settings while the service is idle. Replace the example values with your exact GitHub slug, workflow path, audited blob ID and artifact name. Keep the rest of the file intact.

~~~json
{
  "coverage": {
    "example/reef": {
      "workflow": ".github/workflows/unit.yml",
      "blob": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "suite": "unit"
    }
  }
}
~~~

For each eligible job with a matching blob, the signed-in GitHub CLI may make three additional read requests. The supervisor checks the [latest matching workflow run](https://docs.github.com/en/rest/actions/workflow-runs), requires success on the first attempt, validates the [artifact](https://docs.github.com/en/rest/actions/artifacts) identity, repository, run, head and digest, and reads the archive in memory. Re-audit the workflow before replacing its pin. Delete that slug's entry to opt out. No extra provider calls are made.

`covered` and `total` count hits and instrumented executable lines among added lines outside tests and documentation. The percentage is unknown if no changed lines were measured or any changed source with additions lacks line records. Unsupported, expired, rerun, malformed, stale or unverifiable reports remain unknown. The metric does not establish branch or behavior coverage. Existing CI summaries in `plan.ci` remain separate and do not become trusted evidence.

### Recover missing evidence

When coverage is configured, the worker checks up to two recently delivered revisions per tick in parallel with reviews. It prefers newer work within the collector's three-day retention period and excludes partial reviews and held-out families. A missing or unfinished run can be retried after 90 seconds, five minutes, 15 minutes and an hour. Successful runs with no matching report are left unknown. Every recovery verifies the origin, merge base and original head and applies the same workflow, run and artifact checks. It uses ordinary read requests and does not start CI, rerun inference, change a receipt or create a grade.

The separate private `late-coverage.json` cache retains counts and provenance for up to 14 days. The lookup binds repository, workflow settings, revisions and original context. Switching the trust configuration invalidates that lookup. Compare original and late evidence in **Performance → Review evidence → CI & coverage**.

### Follow routine updates on main

For a permitted version update the verifier reads GitHub's current main SHA. If that commit is missing locally, it fetches only the pinned object and its required history from the matching registered GitHub origin without changing branches, tracking refs or the checkout. All history and collector checks still apply. An unavailable object keeps coverage unknown.

Exact matching is the default. For a reviewed Council producer, add `"follow_main": true` alongside its `"blob"` in that repository's entry. Keep the audited blob as the fixed baseline. CC never rewrites it. Use this only where you trust the main branch's toolchain updates and have checked that the version lines below are actual workflow steps.

For a different workflow blob, CC checks that the exact file appeared in one of the last four revisions of that workflow on the first-parent history of `main`. This includes recent older branches and excludes changes seen only on a PR. Across those revisions, the candidate must match the audited file byte for byte except for these two fields in the standard producer layout.

- A single quoted numeric `node-version: 'X.Y.Z'` under the same full-commit `actions/setup-node` step.
- The full commit in `uses: ceckert/cuttlecouncil/actions/coverage@…`, provided GitHub returns the same Git tree ID for the entire `actions/coverage` directory at both commits.

A mismatch can add one GitHub read for the main tip and two reads for a changed collector pin. Only immutable collector lookups are cached for 24 hours. The registered clone must contain the audited blob, main tip and relevant history. Unavailable history, failed lookups, files over 16 KiB or any other edit leave coverage unknown. The run and artifact checks still apply. `context.provenance.workflow_blob` identifies the workflow that actually ran.

Review changes to collector code, workflow behavior, test inputs or other actions before replacing the baseline. Remove `follow_main` to return to exact matching, including when retiring a previously accepted version. Existing jobs retain their recorded evidence.

## Publishing from a multi-module repository

The [optional producer](../actions/coverage/action.yml) runs only in CI. Use a dedicated `.github/workflows/council-coverage.yml` on pushes to same-repository development branches. Use a fresh GitHub-hosted Ubuntu 24.04 VM, read-only contents, no secrets, no persisted checkout credentials, full history including `origin/main`, and no shared caches. Pin checkout, Go setup and the collector to reviewed full commits. Select one small tracked Go file whose package has unit tests as the smoke input. For example, after checkout and tool setup:

~~~yaml
- uses: ceckert/cuttlecouncil/actions/coverage@REPLACE_WITH_REVIEWED_FULL_COMMIT
  with:
    smoke-file: internal/example/example.go
    vitest-workspaces: app shared
~~~

Pin that workflow blob locally with suite `council-lines`. The collector measures changed source files relative to the merge base with main. On workflow edits it also verifies the smoke input. Workflow-only changes have no measured source lines. Only the filtered LCOV artifact is uploaded, with three days of retention. An absent or late upload is unknown at review time.

- Go uses package tests with atomic coverage. The collector projects blocks onto statement starts in the original Go syntax tree. Mixed hits on one line count as uncovered. Comments, blank lines and uninstrumented code do not contribute.
- The optional TypeScript path expects a compatible Node version, a frozen pnpm 12.23.0 workspace with a `build:libs` script, and Vitest with a matching V8 provider in the package or `tests`. It uses [related tests](https://vitest.dev/guide/cli.html#vitest-related) for changed TS/TSX sources in the listed packages. Dynamic imports and cross-package tests can escape this selection. Keep the normal full CI gates.
- Tests run as an unprivileged user against a disposable copy without Git metadata, runner variables or write access to the collector. This limits exposure. Test code can still influence the measurements it emits and make network requests. Only use this on trusted internal branches, never on privileged runners or as proof of correctness. Review new action commits and workflow pins together.
