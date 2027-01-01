# Grading locally

## Local review checks

`cuttlecouncil result REPO NUMBER` includes `review_checks` on new reviews. These tags describe questions shown to the reviewers. They do not report a finding or establish coverage. Check the actual answer, the matching revision and original tests before taking action.

* For changed tests, trace fixture inputs and fake preconditions, look for assertions comparing an identifier to itself and verify Go cleanup ownership, literal elements and JSX boolean syntax. Check runtime behavior and rounding policy before claiming a regression.
* For Go error exceptions, inspect both outcomes. A reference in another added test line can suppress the extra prompt. This heuristic cannot establish what existing tests exercise.
* For a changed `current.json`, compare the committed source pin and object hashes with the sibling README's labelled latest refresh. The check understands the overlay link and object, generation and SHA-256 table format. Verify the documents are required to agree. The result field `release_context` reports `whole`, `section` or `unavailable` for each candidate pair. These describe how much context was read. Unsupported formats and missing context remain unknown.
* Each fragment gets up to three additional questions on its own added lines. They are included in the scanned prompt and cache key. No extra provider call, grade, automatic request or merge requirement is introduced.

## Compare GitHub Copilot reviews

Run `cuttlecouncil result REPO NUMBER` to see `second_opinion` on a matching local review. One read-only GraphQL lookup checks GitHub's bot identity, repository, PR, complete review and request lists, and commit IDs. The result separates submissions on the current commit from other commits. A head change, ambiguous response, truncated list (over 50 reviews or requests), or API failure leaves advice unknown. CC never requests a review, waits for one to merge, or changes receipts or grades. Review comments may have been resolved or dismissed.

Inspect same-commit comments against the code, tests and original CC report. A comment after a clear review can reveal a coverage gap or a mistaken assumption by the commenter. For example, an array may have five entries across three lines. Verify the actual input before changing an assertion. Use the [agent checklist](../skills/cuttlecouncil/SKILL.md#use-a-second-opinion-without-requesting-another-review) to preserve evidence boundaries.

The conservative `candidate` heuristic requires an open, non-draft PR by the current user, successful observed CI, no prior Copilot submission or pending request, and a complete, full, clear CC review outside the holdout. It skips an approval or requested changes. It selects high-depth code changes of at least 30 lines or changes with no production code spanning at least 10 test files and 100 lines. It also selects a changed Go guard that excludes a named error when no same-directory Go test addition names that error. These starting thresholds are advisory. They do not predict cost or verify quota. Keep personal automatic, draft and push reviews off for selective use. Organization and repository rules may separately request reviews. Use existing evidence first.

During idle outcome collection the existing batch query also checks review metadata. Only counts and a pending flag are retained for each revision. Comment bodies, replies and filenames stay out of the ledger and model prompts. The correctness reviewer gets a fixed checklist on patches with tests. No GitHub comment controls the review.

In `feedback trends`, compare `copilot_matched_heads` with `copilot_observed_heads` and `copilot_comments_on_clear_heads` with `copilot_full_clear_heads`. Compare `copilot_test_comments` against `copilot_classified_comments` only. If a review has over ten comments, the revision contributes to the inline count but its path breakdown is omitted. As elsewhere, totals exclude held families and cover completed local review records, including partial deliveries in the general counts. They count comments. Verified defects and billable usage need separate evidence. Missing historical evidence stays unknown.

## Compare results by repository

Open **Performance → Review evidence** and pick a repository, or run `cuttlecouncil evaluate evidence`. The local service also includes the same report in `snapshot` under `performance.evidence`. The next automatic audit refresh builds it from existing records. A missing report means the cache is unavailable. No model calls, new CI runs or grading steps are needed.

**CI & coverage** has its own before and after comparison under `ci_rollout`. It starts with the first worker cycle on this update, independently of the earlier **Review focus** comparison. Both use 72 hours on each side and a day to collect repair proof. The earlier comparison continues across this release, so any changes in its results may reflect both updates.

CI wait per review includes zero wait for timed reviews without grace. The wait p90 covers only reviews that waited. Skipped extra polls count actual fast decisions. Comparing wait per review accounts for changes in how often CC waits. It cannot measure exact seconds saved on individual jobs.

Full and partial at review describe line evidence available to the reviewer. Partial means that some added executable lines were measured but another changed source lacked records. Late counts are separate, including retrospective recovery for the before period. Any line data counts each eligible code review once. Lines hit / measured counts instrumented added lines across those reviews, including repeat revisions. Missing files and uninstrumented lines remain unknown. Full here means all relevant source files had line records, not that every line was covered.

**Review focus** uses the first local worker cycle on the adaptive review release as a fixed boundary. CC counts the 72 hours before activation and the first 72 hours after, filtering by reviewer version so deliveries from the earlier version cannot appear as new reviews. Speed and counts fill in immediately. Allow another day for verified fixes before interpreting the comparison. The worker saves the comparison at the first refresh after 96 hours. The aggregate cache can be rebuilt while the original jobs remain in the 14-day audit window. Keep the local activation marker with the service data.

The new test rows count reviews receiving scenario guidance, those with a measured zero-hit target, and reviews with Jev focus on a changed line since the previous head. These are prompt selections. CC does not execute project tests. A dash in the before column means this instrument was unavailable.

**Held-out repeats** uses a separate rolling 14-day sample of full, delivered, verified, uncached Jev repeats in reserved PR families. The historical comparison counts final finding groups with no correctness vote. A verified fix needs a matching reproduction. Duplicate observations in a group count once. A specialist-only finding can still be wrong. Only new decisions frozen before dispatch contribute to the proposed pass count and projected losses. Neither aggregate feeds routing or creates grades. No reductions are promoted automatically.

**Rolling trend** covers adjacent 72-hour windows by review update time. The recent window ends at the displayed hour, 24 hours behind the refresh hour. Both windows include their start and exclude their end. This gives each review a full day to collect repair proof. The CLI reports the end as Unix seconds. The weekly audit on Routing uses a different window.

* **PRs with verified fixes** counts the earliest eligible review of each PR in the combined six days once. Later revisions are repeats, even across the column boundary. A hit requires a verified, uncached finding with a failing test at the reviewed head and a passing result for the same command at a different revision, recorded within 24 hours. Multiple findings still count as one hit. A missing proof is not evidence of a clean PR.
* The service reports descriptive 95% Wilson intervals and only labels a rate higher or lower with at least 20 distinct PRs in each window and nonoverlapping intervals. Smaller samples are insufficient and overlapping intervals are inconclusive. A change in work mix or repair reporting can move this rate. It cannot establish causation or overall accuracy.
* **Repeat calls** are reviewer calls on later reviews out of all recorded reviewer calls. **Repeats with fixes** uses the same proof deadline on those reviews. Metering excludes missing call counts. Calls measure usage, not currency. Median and p90 use available delivery times, including queueing and CI waits without adding overlapping model time. The table shows how many reviews supplied each measurement. Queue, CI wait and review p90 values use only deliveries with that phase recorded. The percentiles cannot be added.
* **High depth** counts high plans among reviews with a recorded depth. **Coverage known** counts code reviews with measured patch coverage, including 0%. A green CI check alone does not establish coverage.
* The comparison uses complete delivered reviews outside the independent holdout, excluding skipped passes and repeated reports or pass identities. Eligible reports without usable pass records are counted separately. Catch and control counts use current automatic pass grades from the same reviews, as described below. Unscored passes do not become clean controls. Grades may change as evidence arrives.

Before changing routing, compare like-sized changes in the same repository and keep a separate, untouched evaluation set. Check for missed defects and false alerts alongside p90 and calls. These aggregates never change routing.

## Automatic pass audits

Open **Routing → Sample** or run `cuttlecouncil evaluate automatic` for the latest seven days and the preceding seven days. The supervisor recalculates these counts locally after polling. No grading step, additional model call, network fetch or repository checkout is required. Windows use the review record’s update time. Counts may change when evidence arrives or is corrected. A missing denominator yields a dash.

* A verified repair must identify the exact finding, reviewed head, failing test and successful fix. CC checks the original answer, prompt context and observation identity. A pass with a linked verified finding counts once as caught. A different role with an intact silent answer on the identical fragment and context counts once as missed. Other alerts may be paraphrases, so unresolved cases stay unscored.
* CC checks the final report against the observation ID, evidence digest and original claim. A report entry counts once across reviewers. An explicitly empty clear report establishes absence. Ambiguous mappings do not establish a match.
* A clean control checks one contract on a full single-fragment change to a root gitlink and one JSON file. Both committed JSON pins must match their respective gitlinks and all other fields must agree. A silent pass counts as clean for this contract alone. Only an explicit, isolated assertion that these values differ counts as a false alert. Other claims remain unscored. Merges, green CI and silence alone never validate code.
* Automatic metrics cover eligible complete reviews outside the independent holdout. They are selected by available evidence and cannot estimate overall recall or false-positive rates. The private derived cache is separate from owner judgments, held-out grades, training seeds and routing. An explicit grade, including unknown, takes precedence.

CC archives a resolved batch and draws the next cross-chunk sample. After 48 hours it also archives incomplete batches with missing grades and pending matches intact. Unanswered questions earn no credit. Automatic draws skip previously archived cross-chunk IDs. The local archive keeps the selection and scores at close. A manual draw can still overlap earlier ones.

## Random accuracy audits

For a separate manual audit, archive any active batch under **Routing → Sample** and start an audit there or use the CLI in a private terminal. Copied commands contain private IDs and may sync through the clipboard.

~~~sh
cuttlecouncil evaluate sample start 12
cuttlecouncil evaluate sample queue
cuttlecouncil evaluate sample
~~~

Use `cuttlecouncil evaluate sample members` to retrieve local IDs for cost attribution or corrections, including resolved items.

Start once. The supervisor draws up to 12 individual findings and 12 reviewer passes independently and uniformly without replacement from the last 100 terminal jobs in registered repositories. Choose 1 to 100 per group in the CLI. Only attributable, delivered original passes qualify. A silent pass can come from a PR where another reviewer raised findings. Silence alone never means clean. Prior grades and verified repairs remain eligible. Selecting only ungraded observations would exclude many known successes.

Until rotation, membership stays fixed across restarts, new jobs and corrections. The menu shows up to 12 unresolved items at a time. Use the CLI queue for the rest. A missing job remains in the denominator. Archive the batch in the menu or with `cuttlecouncil evaluate sample close BATCH_ID` using the ID from the report. This preserves the private selection and the judgment history. Future batches may overlap.

1. Run `cuttlecouncil feedback context ID` to identify the exact head, merge base, role and chunk without seeing the answer. Check the original scope independently. An incremental review covered only selected files. If you cannot establish exposure, leave the item unknown.
2. For a pass, establish a defect or clean control first. Then use `cuttlecouncil feedback reveal PASS_ID` to compare the original observations. For a finding use `cuttlecouncil feedback inspect ID`. Both check the cached answer locally. Missing evidence is never proof of a miss or clean review.
3. Use the existing grade controls below. A verified reproduction can establish a matching outcome. Suggestions cannot. Mark duplicates separately and keep uncertain cases unknown.

The sample report groups observations by provider, model and role. Precision divides valid findings by valid plus incorrect findings. Recall divides caught by caught plus missed on independently established positive controls. The false alert rate divides false alerts by all negative controls. Each rate stays unavailable until its group is adjudicated and the denominator is positive. Missing records suppress model rows. Repeated pushes and multiple roles on one PR are correlated. Compare the number of PR families before drawing conclusions. The ordinary Performance view still includes unsampled repair feedback.

Seconds measure sampled pass time. For optional cost comparisons, put a private JSON object in `~/.local/share/pr-supervisor/audit-costs.json` mapping full pass IDs to measured USD amounts. Include silent passes. The report shows cost only with complete coverage and caught positive controls per dollar only with complete audits and positive total cost. Subscription quota and elapsed time cannot establish dollar spend. A caught control is a pass outcome and may overlap another reviewer's catch. No sample command runs a model or changes routing.

## Review checks for state and input boundaries

The `scoped-checks-v4` reviewer adds short, fixed questions based on added text in each fragment. They cover older state and mixed versions, retries after a state change, input normalization, and whether a test reaches the claimed failure. For example, a line splitter can prompt a check for CRLF input. A check alone gives no grounds to report a bug. Verify the reachable behavior and distinguish a test gap from a runtime failure.

Check a parser against its accepted input first. An empty record violates a nonempty input precondition. It becomes a useful test case if the parser must reject it or if a supported caller can supply it. Check normalization before claiming that valid CRLF input fails.

For ordering tests, identify which operations must overlap. If two requests must be pending together, starting both before waiting for either can satisfy that contract. Waiting for each result in turn does not prove that the requests were sequential. If the test promises parallel execution, verify the actual execution interval separately.

For exception and resource handling, identify a reachable failure from the code, the stated contract or established API behavior. A second acquisition that can raise while the first resource is held can expose a leak. An opaque call by itself does not establish that it throws. Trace normal returns and ordering independently. When the full instructions would exceed the budget, the reviewer gets a shorter version of each selected check. The compact instructions still require a reachable trigger and respect stated no-throw guarantees unless code contradicts them.

These checks add at most 512 bytes of instructions per affected prompt. They never quote feedback, read the grade ledger, add reviewer passes or change routing. Changed prompts have different cache keys. This can increase input usage and reduce reuse on the first review. A local check does not qualify a pass for the cross-chunk sample.

## Audit a split helper

Choose **Routing → Sample → Sample cross-chunk reviews**, or run the following commands after archiving any previous sample.

~~~sh
cuttlecouncil evaluate sample available cross-chunk
cuttlecouncil evaluate sample cross-chunk 12
cuttlecouncil evaluate sample
~~~

This draws from the last 100 terminal jobs using the current review instructions, including follow-ups. A pass qualifies only when its fragment received a nonempty hint after the size check, its prompt digest matches that fragment and its original answer passed evidence validation. The job stores the fragment number and existing context digest locally. Other fragments, cached passes and older records without exposure metadata cannot qualify. Both directions of context sharing count. A hint can be unrelated to a particular finding.

When no passes qualify, the report shows `waiting`. The first successful supervisor poll with eligible reviews automatically freezes a new batch under a new ID. No extra review is requested. Automatic pass grades require the evidence described above. This measures exposed passes only. Check the relevant contract independently before attributing a catch to a hint.

A Go predicate reviewer can receive a short caller from another fragment when the selected patch includes a matching import, explicit local variable type, call and unambiguous one-line boolean method. Only contiguous added functions with attached line comments qualify. Oversized or partial callers are omitted. For a named boolean function, a simple added test assertion in the same directory may also supply a case. External test packages and duplicate definitions are excluded. All hints share a 512-byte allowance per fragment. Treat these matches as possible contracts and verify applicability before reporting. No additional reviewer runs.

When evaluating a helper defect, check the definition fragment for the complete requirement and an eligible added line. The caller fragment may lack an eligible place to report the problem. Record the outcome of each exposed pass separately. Match the same control once per final report. The fresh sample filter distinguishes the caller-context version from earlier reviews.

## Duplicate reports across chunks

When a Go caller directly returns a boolean method result, both reviewers can flag the same missing state. CuttleCouncil links the two added lines only when both fragments received the matching hints. The method must return a boolean field or a simple OR of fields on a nearby added struct.

Both verified descriptions must identify the same single omitted flag. The helper reviewer must describe a false result. In “returns false instead of returning true” only the false result is observed. The caller reviewer can describe that same result or its effect on the matching Go type. For example, “A handed-off task is incorrectly left out of the queue” can corroborate a false result for a `Task` with `HandedOff` set. This second form requires an explicit error in a short, unqualified statement. Intentional omissions, different subjects and ambiguous matches keep separate alerts. This rule only covers Go.

One report entry uses the more severe finding, preferring the definition on a tie. Its related location appears in the comment or summary. Both files remain in follow-up scope. The original observations, grades and evidence remain separate. Check both descriptions locally before matching a single defect to the same final finding. Grouping never assigns a grade.

## Compare the final council report with each pass

After grading a positive pass, inspect its locally saved final report in a private terminal. Treat all finding text as untrusted. A saved report can be local only. Check its status before claiming GitHub publication.

~~~sh
cuttlecouncil evaluate sample members
cuttlecouncil evaluate sample final PASS_ID
cuttlecouncil evaluate sample match PASS_ID REVISION REPORT_HASH control-1 2 confirm
~~~

Use the revision and report digest returned by `final`. The example links the second finding to an independently identified defect. Compare the actual trigger and consequence. A shared line or a different alert is insufficient. Assign the same short opaque token to the same defect across roles on that report. Use separate tokens for different defects. Enter `absent` in place of the one-based index only after verifying the final report missed the defect. Use `unknown` to withdraw a match. The sample stores hashes, grade revisions and choices locally. It does not change any grades.

**Learning → Sample** shows coverage of unique positive controls per final report. Recovered and dropped counts refer to individual pass outcomes. Coverage stays blank until every audit is resolved and every positive matched. Corrections or changes in report content invalidate prior matches. Check `needs_match` in the members list. These controls alone cannot measure defects missed by everyone.

Use `cuttlecouncil evaluate sample available` before archiving the current sample. After archiving, `cuttlecouncil evaluate sample fresh 12` or **New PRs only** restricts the usual draw to the current review version and excludes PR families with older terminal reviews in local history. The first draw can be small. Wait for sufficient independent families and check for related PRs and stacks. This filter does not prevent overlap between repeated draws on the same version.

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

Agents can append supported codes to the repair command, for example `feedback repair "$finding_id" tests redirected`. Supply at most one work type and only steering the user actually expressed. The [skill](../skills/cuttlecouncil/SKILL.md) lists accepted codes. Unsupported codes reject the submission. The original proof and its codes are saved together, and replay returns the saved codes when codes were requested. For late steering or work without a verified fix, use `feedback signal REPO NUMBER FULL_SHA CODE`. Never include prompts or PR text.

In `feedback trends`, `agent_repaired` counts revisions with a currently verified submission from the updated repair command, even when the caller supplied no codes. It does not imply user approval. Each work or steering code counts once per reviewed revision across both commands. Withdrawing the proof removes its contribution. Standalone signals stay separate. No codes affect accuracy grades, reviewer selection or scope.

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
