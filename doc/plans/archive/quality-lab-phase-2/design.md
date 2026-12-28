# Quality Lab Phase 2 — comparison and personal history

## Scope

Serve Chinese display names for bundled profiles in history, detail and comparison. Keep the
original title in source records and exports and make both names searchable. Work from the
SQLite review index so analysis can run offline, without fetching source frames for a whole
history. Add the statistics to the Quality Lab review response in the same read transaction.

## Comparison and personal history

Compare a selected shot with a second record from searchable, paged history. Align actual
curves at elapsed time zero and use both durations and independent gaps. Show signed metric
differences. Changing comparisons or the statistical window must preserve a local draft.

Use the selected source and original profile title, with strictly earlier, comparable timestamps.
Take the latest 10, 30 (default) or 100 eligible shots. Include pending and accepted records by
default, with an accepted-only option. Exclude tombstones, stale/excluded labels, maintenance,
incomplete telemetry and recorded nonpositive yields. Skip missing fields per metric. Report
sample size and mean, showing median and interquartile band from five observations per metric.
Keep recorded measurements separate from manual measurements and use only current accepted
reviews for tasting scores. Compare execution to history, without inferring flavor from telemetry.

## Verification

Exercise aliases, search, time boundaries, skipped rows, per-metric availability, small samples,
source isolation and review updates. Verify the Docker UI with synthetic records on desktop
and mobile, including navigation, draft safety and missing data. Check the deployed version,
read-only history, baseline and incremental worker on Unraid.
