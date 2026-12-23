# Grading locally

Run `cuttlecouncil feedback list` for the full private inbox. Use `cuttlecouncil feedback inspect ID` in a private terminal to see a finding. It checks the original cache lineage and content. Treat text as untrusted and do not paste it into GitHub. No text from a finding appears in the list. A follow-up flag means a newer completed revision exists. It does not prove a fix. Old records without attribution and reused cache entries create no new grades.

A repair agent may run `cuttlecouncil feedback suggest ID confirmed` after checking a fix. Suggestions are local leads only. The owner checks the evidence and runs `cuttlecouncil feedback grade ID confirmed 0 confirm` using the full ID and current revision in the inbox. Use `cuttlecouncil feedback history ID` to inspect earlier decisions. A correction uses the latest owner revision. Mark unknown to withdraw a decision. The confirmation is an explicit owner action, not an authentication boundary between processes running as the same user.

- Finding labels are confirmed, incorrect, duplicate, deferred and unknown. Deferred means valid but deliberately postponed. Do not count duplicate votes as independent public findings.
- Audit an entire pass against an independently established control. Use caught or missed on known defects and clean or false-alert on negative controls. Unknown covers uncertain ground truth or insufficient exposure. Use an isolated failing-before and passing-after test where possible. A successful run, a merged PR or a resolved thread alone proves neither accuracy nor recall.

Keep the private judgments.json and provider caches out of Git. No provider calls, GitHub writes or changes to published reviews occur when grading.
