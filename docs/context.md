# Local context and test evidence

After the normal path, patch and prompt checks, the supervisor annotates each new review job with a private `context` record. Inspect the record with `cuttlecouncil show JOB_ID` in a private terminal. The existing planner, CI grace, role selection, review prompts, labels and public receipt stay unchanged. A context failure leaves evidence unknown. No PR code, tests, hooks, parsers supplied by a project or dependencies run on the workstation.

## Reading the record

The index counts changed lines, hunks and branch-like edits for each directory and language. It finds nearby references to edited Go functions, TypeScript declarations and Terraform resource names, then counts candidate caller files, test files and assertion-like patterns. A test edit in that group is also included. These are local lexical hints. A name match can be coincidental and dynamic calls, cross-directory imports, other modules and tests outside the bounded neighborhood can be missed. A test match or a successful check cannot establish measured coverage.

Only committed regular blobs at the head are considered. Unapproved sensitive names and symlinks are skipped. Full text for eligible files is scanned together before analysis. A scanner failure drops the optional source index. The result stores counts and a fingerprint, never source, test names or paths. The `indexed` state describes the bounded scan. `partial` means omissions and `unknown` means insufficient evidence. Treat missing counts as unknown. Older jobs have no context.

Limits include 256 changed paths, eight directories, 16 groups, 48 candidate files, 96,000 bytes per source file and 384,000 source bytes overall. Beyond 16 groups the index preserves change totals in one unclassified group. Unsupported or ambiguous patches stay on the regular review path. No local evidence reduces normal review scope.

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

For each eligible job with a matching blob, the signed-in GitHub CLI may make three additional read requests. The supervisor checks the [latest matching workflow run](https://docs.github.com/en/rest/actions/workflow-runs), requires success on the first attempt, validates the [artifact](https://docs.github.com/en/rest/actions/artifacts) identity, repository, run, head and digest, and reads the archive in memory. Re-audit any workflow change before updating the pin. Delete that slug's entry to opt out. No extra provider calls are made.

`covered` and `total` count hits and instrumented executable lines among added lines outside tests and documentation. The percentage is unknown if no changed lines were measured or any changed source with additions lacks line records. Unsupported, expired, rerun, malformed, stale or unverifiable reports remain unknown. The metric does not establish branch or behavior coverage. Existing CI summaries in `plan.ci` remain separate and do not become trusted evidence.
