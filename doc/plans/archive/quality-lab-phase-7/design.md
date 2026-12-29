# Quality Lab Phase 7 — from history to tuning trials

## Scope

Ship 7.1–7.3 together as 0.14.0 in the standalone service. Keep the current browser, read-only Decaid client, SQLite and standard library. Treat a source change as a change of workspace. Phase 7.4 onward is deferred.

## Decisions after Opus 5.6 assessment

The overview uses one read snapshot of active history, including compact per-shot metrics, existing diagnostics and recipe identity. Local days default to Asia/Shanghai. Undated and offset-free records stay in all-time results with a warning. Daily drill-down lists the contributing records. Count eligible samples separately, show coverage, separate manual weights from annotations and targets, and keep missing ratings distinct from zero. Compare consistency within one recipe. The existing history screen remains available for individual records.

Proposed groups require a shared recipe, equipment context and nearby dates. Missing metadata lowers confidence. Candidates and priority tasting order never write labels. Only fill empty fields. Preserve pending reviews and allow explicit exclusion of pending samples. Preview exact source, versions and revisions, apply atomically, and undo by appending compensating review events only while the whole batch still matches. Store operation history and deduplicate retries. Never infer a tasting score.

Start one local experiment at a time per source, from an eligible saved baseline and a specified grind, dose or temperature change. Use a stable baseline, a revision watermark and extraction time to avoid pairing old imports. Show later candidates, missing controls, intervening shots and competing changes. Require explicit pairing, preserve snapshots, separate human feedback from measured deltas, and flag subsequent source changes. Do not send machine commands.

## Calendar and experiment boundaries

The local calendar also controls browser history filters and bean age. Raw timestamps and the default HTTP history filter retain their recorded dates. Daily use sums available weights. Stability uses the rolling median absolute deviation of the last ten durations with at least five eligible shots from one recipe. Golden similarity uses the most recent same-recipe reference in the batch. An experiment records the numerical suggestion shown by the client, when available, alongside the actual target and personal feedback. A dial inferred from the active bean needs explicit verification.

## Verification

Test upgrade from v3, old annotations, no ratings, offset boundaries, eligibility and sample counts. Exercise concurrent edits, repeated apply/undo, interrupted transactions, cross-source isolation, adverse pairings, feedback and revisions after confirmation. Use a simulated source, SQLite fixtures, local Docker and browser probes at phone and desktop widths. Preserve a pre-upgrade backup before deploying a new schema.

## Review decisions

Advice and experiments share a dose selection rule. Prefer a manual dose, then a positive source annotation, then a valid target. Decaid can populate an annotation from the target, so a matching value is labeled as a target. Overview consumption requires a recorded value. A score or tasting note added during a trial keeps the original snapshot available for pairing. A changed source revision, setup or eligibility blocks it. Keep the extraction time gate for late imports and surface potential clock skew. Group interleaved histories within each recipe and equipment context before applying time limits. Windows installations use the tzdata package for IANA calendar data.
