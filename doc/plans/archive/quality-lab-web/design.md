# Quality Lab web review

## Scope

Serve a local Chinese history and annotation workspace from the existing Python container. Use
same-origin static files, an indexed review queue, an on-demand shot view and local append-only
reviews. Decaid access stays GET-only. Keep local observations, measured outcomes, imported
annotations and deterministic assessments distinct in the interface and exports.

## Storage and concurrency

A versioned SQLite upgrade adds a compact per-revision search index and local review events.
Identify a review by source and shot, track the reviewed revision, and reject edits against
an outdated review or source revision. Compare telemetry and recorded coffee/grinder context
when deciding whether a prior label needs confirmation. Clearing and restoring append events.
Preserve historical reviews when shots disappear and later return.

Stage remote responses before publishing a reconciliation. A separate, process-safe guard
serializes sync attempts while annotation transactions can commit during network requests.
Keep the published batch atomic, with a savepoint per shot. A failed save leaves edits visible.

A missing majority can indicate a truncated list or a switch to another source. Hold the entire
batch until the source recovers or a manual sync confirms that specific set of missing revisions
and listed IDs. This prevents newly received IDs from changing the denominator on the next run.
One explicit 404 for a listed shot keeps the established per-shot behavior.

Pending items require an explicit disposition. A conflicting edit can be reapplied field by
field to the newest review and requires another save. The review queue uses the shot ID to
maintain selection even when a rating change moves the shot to a page outside the old window.
The chart can skip invalid timestamps and show disconnected segments while the extractor still
checks the original sequence for duration and consistency.

## Verification

Test the v1 upgrade, filters, source isolation, malformed writes and origin validation,
concurrent edits and sync, exports, stale labels, clear and restore. Drive a synthetic history
through the normal web entry point and verify chart controls, continuous annotation, narrow
layouts and persistence after container recreation. Run the repository gate and seek independent
Opus 5.6 review of the working files before handoff.
