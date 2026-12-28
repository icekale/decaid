# Quality Lab Phase 3 — personal rating estimates

## Review follow-up

Separate accepted manual measurements from Decaid annotations in comparison and history.
Clarify the dose provenance and cache behavior. Deduplicate equal timestamps in the plot
while retaining missing and reversed frame breaks. Preserve pending filters across UI locks.

## Model and limits

Estimate the local 0–10 rating after a shot using a five-neighbor regression on duration,
pressure and flow means and standard deviations, and mean group temperature. Use only
complete cached telemetry from the current extractor, matching the active source and exact
profile title. Each shot contributes at most its latest accepted, issue-free rating. Exclude
deleted, stale, excluded, unscored, maintenance and current shots. Keep annotations, manual
measurements, sensory inputs and predicted scores outside the feature vector.

Compute the model on demand in one SQLite snapshot. When estimating a selected shot, use
only earlier comparable shots. Report readiness independently of the Phase 2 window. Order
eligible saved labels by their actual save times for chronological validation. Simulate
predicting the next label available to the reviewer, using strictly earlier saved labels and
a median baseline. Show validation counts and both mean absolute errors. Withhold the numeric
estimate for sparse or uniform data, unreliable validation, or a distant query. Present the
estimate separately from the editor and never write it into a label. Support explicit reuse
of an imported score as a draft, subject to review and save.

## Initial thresholds

Require 80% coverage per sensor, a positive duration and an eligible shot. A missing yield
is acceptable. An invalid or zero annotated yield disqualifies the record. Normalize the six
dimensions by their training population standard deviations with floors of 1 second, 0.1 bar
for each pressure statistic, 0.1 mL/s for each flow statistic and 0.3 °C for temperature.
The floors bound the effect of nearly constant sensors. Require all five neighbors within
4.5 standardized Euclidean units. Resolve ties by saved time and shot ID. Round the mean
rating to one decimal place.

Start at 20 ratings. Hold out the last quarter, capped at 20. Each replay trial requires
15 earlier labels and five nearby shots. Compare the two mean absolute errors to two decimal
places over at least five common trials. A tie suppresses the estimate. This is a preliminary
local check. Ratings can be sparse, edited, influenced by previous estimates, or span beans
and recipes sharing a title. Validate on future tastings before assuming generalization.

## Acceptance

Use synthetic data to verify selection, zero and missing ratings, backfilled and changed
labels, held-out errors, weak models, score bounds, source isolation, and draft safety.
Verify the deployed service against the current history, without adding production labels.
