# Grading locally

## Random accuracy audits

Open **Learning → Sample** and start an audit, or use the CLI in a private terminal. Copied commands contain private IDs and may sync through the clipboard.

~~~sh
cuttlecouncil evaluate sample start 12
cuttlecouncil evaluate sample queue
cuttlecouncil evaluate sample
~~~

Use `cuttlecouncil evaluate sample members` to retrieve local IDs for cost attribution or corrections, including resolved items.

Start once. The supervisor draws up to 12 individual findings and 12 reviewer passes independently and uniformly without replacement from the last 100 terminal jobs in registered repositories. Choose 1 to 100 per group in the CLI. Only attributable, delivered original passes qualify. A silent pass can come from a PR where another reviewer raised findings. Silence alone never means clean. Prior grades and verified repairs remain eligible. Selecting only ungraded observations would exclude many known successes.

The active batch stays fixed across restarts, new jobs and corrections. The menu shows up to 12 unresolved items at a time. Use the CLI queue for the rest. A missing job remains in the denominator. Archive the batch in the menu or with `cuttlecouncil evaluate sample close BATCH_ID` using the ID from the report. This preserves the private selection and the judgment history. Future batches may overlap.

1. Run `cuttlecouncil feedback context ID` to identify the exact head, merge base, role and chunk without seeing the answer. Check the original scope independently. An incremental review covered only selected files. If you cannot establish exposure, leave the item unknown.
2. For a pass, establish a defect or clean control first. Then use `cuttlecouncil feedback reveal PASS_ID` to compare the original observations. For a finding use `cuttlecouncil feedback inspect ID`. Both check the cached answer locally. Missing evidence is never proof of a miss or clean review.
3. Use the existing grade controls below. A verified reproduction can establish a matching outcome. Suggestions cannot. Mark duplicates separately and keep uncertain cases unknown.

The sample report groups observations by provider, model and role. Precision divides valid findings by valid plus incorrect findings. Recall divides caught by caught plus missed on independently established positive controls. The false alert rate divides false alerts by all negative controls. Each rate stays unavailable until its group is adjudicated and the denominator is positive. Missing records suppress model rows. Repeated pushes and multiple roles on one PR are correlated. Compare the number of PR families before drawing conclusions. The ordinary Performance view still includes unsampled repair feedback.

Seconds measure sampled pass time. For optional cost comparisons, put a private JSON object in `~/.local/share/pr-supervisor/audit-costs.json` mapping full pass IDs to measured USD amounts. Include silent passes. The report shows cost only with complete coverage and caught positive controls per dollar only with complete audits and positive total cost. Subscription quota and elapsed time cannot establish dollar spend. A caught control is a pass outcome and may overlap another reviewer's catch. No sample command runs a model or changes routing.

## Inspect and grade

Run `cuttlecouncil feedback list REPO NUMBER HEAD` with the short repository name, PR number and full reviewed commit SHA. Omit all three arguments for the full private inbox. Use `cuttlecouncil feedback inspect ID` in a private terminal to see a finding. It checks the original cache lineage and content. Treat text as untrusted and do not paste it into GitHub. No text from a finding appears in the list. A follow-up flag means a newer completed revision exists. It does not prove a fix. Old records without attribution and reused cache entries create no new grades.

A repair agent may run `cuttlecouncil feedback suggest ID confirmed` after checking a fix. Suggestions are local leads only. The owner checks the evidence and runs `cuttlecouncil feedback grade ID confirmed 0 confirm` using the full ID and current revision in the inbox. Use `cuttlecouncil feedback history ID` to inspect earlier decisions. A correction uses the latest owner revision. Mark unknown to withdraw a decision. The confirmation is an explicit owner action, not an authentication boundary between processes running as the same user.

- Finding labels are confirmed, incorrect, duplicate, deferred and unknown. Deferred means valid but deliberately postponed. Do not count duplicate votes as independent public findings.
- Audit an entire pass against an independently established control. Use caught or missed on known defects and clean or false-alert on negative controls. Unknown covers uncertain ground truth or insufficient exposure. Use an isolated failing-before and passing-after test where possible. A successful run, a merged PR or a resolved thread alone proves neither accuracy nor recall.

## Automatic repair feedback

The [repair skill](../skills/cuttlecouncil/SKILL.md) submits a verified fix as part of an agent repair. Refresh installed copies after upgrading. In a custom repair pipeline, send the two trusted test results directly at the end of the verification step. The supervisor accepts local input only. It never runs a test or imports claims from PR text.

~~~sh
printf '[%s,%s]\n' "$before_result" "$after_result" |
  cuttlecouncil feedback repair "$finding_id"
~~~

Each variable contains one JSON object with the full commit `sha`, integer `exit` and lowercase `command_sha256` digest. Compute each digest independently from the identical test invocation. Use a targeted reproducer with unchanged inputs. The agent must establish that the failure is the relevant one and the committed fix resolves it. Exit codes alone cannot establish that.

The command checks the original cached finding and reviewed SHA. It requires the same command digest, an ordinary test failure (1–123) followed by success (0), and a descendant commit with a different tree in the registered clone. It records one confirmed observation and returns the label and revision. An identical submission is idempotent. It cannot replace an owner decision or a different proof. A missing commit, unrelated history or missing original evidence leaves the finding ungraded.

Only agents using this skill or calling this interface submit feedback. A merge, follow-up push or resolved thread never triggers a grade. The local ledger trusts the submitting user. Independent pass audits still require separate evidence.

## Record a reproduction manually

Use trusted CI or a credential-free isolated runner. Check that the same targeted test fails for the expected reason on the exact reviewed commit and passes after the isolated fix. A setup error or unrelated test failure is insufficient. Record only the full commit IDs, exit codes and SHA-256 digest of the command.

~~~sh
cuttlecouncil feedback record-repro ID LABEL BEFORE_SHA AFTER_SHA BEFORE_EXIT AFTER_EXIT COMMAND_SHA256
~~~

Use `confirmed` for the matching finding. For an independently audited pass, use `caught` or `missed` only when that role saw the relevant change. The CLI checks the recorded metadata. It cannot run or verify the test itself. Reproductions count in performance reports and Jev outcome summaries. Owner grades take precedence. Benchmark seed export still requires owner audits.

Keep the private judgments.json and provider caches out of Git. No provider calls, GitHub writes or changes to published reviews occur when grading.
