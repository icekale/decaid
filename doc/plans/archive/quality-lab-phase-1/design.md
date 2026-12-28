# Quality Lab Phase 1

## Design

Keep historical analysis in a standalone Python service with its own SQLite volume. Decaid
already records numeric machine frames with measurements and setpoints. Reading those fields
preserves their precision, units and missing values and keeps inference off the skin.

Reconcile all shot IDs on demand or at a configured interval and fetch full records over the
existing GET endpoints. A single SQLite writer transaction serializes all three entry points
and uses a savepoint per shot to keep malformed records out of a partial import. An immutable
revision identifies each distinct snapshot per source and shot. Cache only telemetry features
by input hash and extractor version. Attach Decaid annotations separately for the chosen revision
so an edit to a tasting note or yield can reuse the telemetry. Derive assessments on read and
include their rule version and source revision. Retain removed shots as tombstones for recovery.

Compute durations from adjacent, ordered machine timestamps and report observed extraction
phases. Select pressure or flow using the active profile step and compare the measured value
to the current machine setpoint. Gate the consistency score on data and comparison coverage.
Report machine-side volume, scale statistics and annotated beverage yield separately. TDS, EY
and enjoyment are optional user annotations. The available evidence supports an assessment of
machine execution only.

## Acceptance

Verify GET-only reconciliation, failure recovery, revision reuse, missing and irregular data,
time-zone independence, export provenance, and preservation across Docker container recreation.
Use synthetic records and the repository's Flutter verification suite.
