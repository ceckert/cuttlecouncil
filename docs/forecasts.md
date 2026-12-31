# Forecasts and specialist comparisons

Run `cuttlecouncil evaluate forecasts` to read the latest local aggregates by registered repository. They refresh as part of the normal automatic audit scan. No other timer, account, labels, network requests or reviewer calls are required. No estimate enters the planner, changes the panel, approves a review or triggers a retry.

## Duration

The question is how long the **review phase** will take in total, including preparation already completed. This excludes the queue, CI wait and publication. Treat the result as an estimate for a completed full review. Incomplete reviews, cached replies, reused passes and incremental patches have different costs.

The worker considers the earliest eligible delivery per PR in its 14-day scan. The planned roles must match the complete, verified, uncached panel on every chunk, in order. Repeated pass IDs and identical heads cannot add observations. Held families and active sample revisions stay outside the timing study, including other revisions of sampled PRs and other PRs with matching protected heads in the window. These controls do not identify related PR stacks with different commits. To bound memory, the worker withholds forecasts if it exceeds 5,000 families or the protected-set limits.

For each of five UTC dates ending today, the worker trains on reviews completed in the 48 hours **before** midnight and scores arrivals that day. It reconstructs arrival from the completion time minus elapsed phases, with a five-second margin for rounding. The current day is partial. Completed jobs underrepresent very slow work toward the end of a window. A PR contributes one observation across all dates. An earlier test date can supply training data to a later one.

The comparison measures absolute error in seconds on the same cases.

- `baseline` and `baseline_p90` give the mean and 90th percentile error from predicting median duration for the repository, pooling repositories for fewer than eight examples.
- `mae` and `p90` give the corresponding errors from multiplying the number of chunks by median seconds per chunk for the repository and planned panel size. A pool with fewer than eight observations falls back first to the same panel size across repositories, then to all observations. A date with fewer than eight available training examples is skipped.
- `reviews` and `folds` count scored PRs and dates with scores. Fewer than 20 PRs or two dates means `insufficient`. Higher mean or p90 error means `regressed`. A lower mean with no p90 increase means `promising`. Other results are `mixed`.

Only a promising comparison can supply a running full review with a duration estimate once its panel and chunk count are available. The estimate uses a fresh trailing 48-hour pool. The displayed error describes historical forecasts for that repository. It is neither a confidence interval nor proof that reviews have sped up.

## Specialist comparisons

A separate evaluation uses the existing held-out repeat benchmark over 14 days. Held reviews never train the duration estimator.

- `paired` counts eligible full repeats. `specialist_verified` counts verified defect groups observed only by specialists. `verified` counts all groups with a verified repair. Groups on different revisions can describe related defects. Missing repair proof does not establish a clean review.
- `costed` counts the subset with both reviewer-call counts and review-phase wall seconds. `costed_verified`, `calls` and `seconds` describe this same subset. `per_100_calls` and `per_minute` show its observed verified groups per 100 reviewer calls and per review minute. These measurements can change as proofs arrive. They cannot measure dollar savings, causal effects or recall.
- Only `trials` with a recorded advance decision supply the actual and proposed pass counts (`full`, `proposed`), verified groups (`trial_verified`), lost groups (`lost`) and verified losses (`lost_verified`). Proposed passes are a replay of the decision. Production still ran the full panel.
- The routing status is `regressed` for any verified loss and `review` for other lost groups. With no observed loss, fewer than 20 proposed omissions or zero verified trial groups gives `insufficient`. Otherwise it stays `shadow`. No result promotes a policy.

The aggregate is stored with the existing local automatic audit cache. The command and dashboard expose only registered names, bounded numeric summaries and fixed status values. Missing, malformed, future or hour-old results return `null`, as does a changed active sample until the next refresh.
