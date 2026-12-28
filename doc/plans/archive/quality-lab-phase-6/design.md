# Quality Lab 6.1–6.3 — diagnostics, tasting and reference shots

## Decision and scope

Use the existing standalone service, local review events, Chinese UI and read-only Decaid
client. Opus 5.6 identified two important failure modes. A profile title can refer to several
step sequences, and a partial edit can erase other fields on a full replacement. Group by
source, recipe steps and targets. Merge a quick tasting with the saved version and reuse
revision and optimistic version checks. Preserve zero ratings, draft isolation and explicit
consent to include a rating. Keep the dashboard and hosted inference for later work.

## 6.1

Index phase statistics and bounded sensor events per immutable revision. Recompute findings
at read time from strictly earlier eligible shots only. Use 12 to 100 same-recipe references, median
absolute deviations with absolute floors, and two evidence families for the attention queue.
Keep observed sensor faults separate from hydraulic hypotheses. Show elapsed intervals and
measurements, including gaps and limited evidence. Replay history without changing ratings.
Restrict pressure-drop events to stable targets and omit the last second of pump shutdown.
Use one evidence family for scale faults and annotated yield discrepancies to avoid double counting.

## 6.2

Use a source-scoped batch register so a new bag can be entered before its first shot.
Store the selected bag and activation time, and bind eligible new anonymous shots during
publication. Local batch edits take priority over exact imported IDs and automatic links.
Use extraction dates for roast age. Support day ranges, recipes, dial settings and saved
scores. Show a quick card for new shots with an explicit save, defer action and inbox.
Migrate schema 2 transactionally, preserve all existing events, and keep writes in SQLite.

## 6.3

A saved golden flag marks a personal reference. Restrict automatic matches to the same
source, batch and recipe. Compare observed time on a 100 ms shared grid with gap guards,
retain phase and duration differences, rank close reproductions and shade the middle 80%
of three or more reference traces. Similarity describes the recorded curves alone. Weight
coverage varies widely, so present it separately and compare the same three core channels
for every ranked shot. Calculate only the latest match on detail reads and defer ranking
and interval generation until the comparison is requested.

## Verification

Exercise the old database, repeated migration, source isolation, conflicting saves, bad
telemetry, flat populations, changed recipes, missing sensors, incomplete comparisons and
the local Docker browser on narrow and wide screens. Inspect the anonymous distribution
on the read-only deployment backup through a disposable copy. Use synthetic edits for
acceptance and a simulated Decaid HTTP source for incremental sync.
