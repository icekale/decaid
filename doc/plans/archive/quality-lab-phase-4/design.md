# Quality Lab Phase 4 — next-shot adjustments

## Prerequisite review

Opus 5.6 identified optimistic replay on reverse-entered ratings and false positives on
random labels. Require both an earlier extraction and an earlier review save for every
training observation in replay. Retain at least 15 training ratings, evaluate up to the
last 30 subsequent ratings, and require 20 usable trials before displaying an estimate.
Require a decrease of at least 20% and 0.2 rating points in mean absolute error, plus
strict wins on at least 70% of those trials. These are conservative initial settings.
Keep pending counts separate. Repair obsolete telemetry and derived indexes at startup,
skip invalid training cache entries and keep review GET requests free of cache writes.

## One change at a time

The standalone service shows advice in Chinese. It reads saved records and issues no
machine commands. Many imports omit the coffee, grinder and setting. Allow optional
local identification of the batch and grinder and a local grind setting on the existing
review, with the same version checks, clearing, recovery and export behavior.

Surface a missed yield target or a preparation problem first. With sparse history, use
explicit fast or slow observations to suggest one small grind change. Otherwise explain
what to record. Never map a grinder dial number to a direction without calibration.

For a personal trial use earlier valid accepted ratings from one source, recipe, coffee,
grinder and yield target. Compare one recorded dial setting, measured or target dose,
or a uniform shift of all step temperatures. Separate dose origins. Show one trial
with both sample counts, medians and a comparison shot. Report
an observed association. The Phase 3 estimator has no setting inputs and cannot predict
the effect of changing a setting. Keep it out of the adjustment calculation.

Deviation from target yield beyond the larger of 1 g and 5% triggers a measurement check.
Require at least three records per group. Require a median advantage of one point, limit
dose changes to 0.5 g and step temperature shifts to 1 °C. Grind settings are identifiers.
Rank eligible groups by median, then count and recency. The comparison shot is closest to
its group median, breaking ties by recency. The initial cutoffs are heuristics. Tasting
validation is outstanding. An imported zero grind setting needs local confirmation.

## Acceptance

Exercise random labels, out-of-order reviews, schema repair, data isolation, single and
multi-parameter changes, sparsity, maintenance and invalid records. Test the local Docker
UI with synthetic reviews. Check the existing Unraid history on a read-only snapshot,
then verify the upgraded service and sync worker without adding production labels.
