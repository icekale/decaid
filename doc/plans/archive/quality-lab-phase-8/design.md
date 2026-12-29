# Quality Lab 0.15.0 · Shot reports, similarity and drift

A report answers three questions about a selected shot. How does it compare with earlier shots? Which curves resemble it? Has this recipe changed over time? All three views derive from the current source and local review state in a SQLite read transaction. Existing and incrementally synced revisions use the same indexes and schema v4. Analysis runs locally on CPU.

## 8.1 · Evidence

Use the existing exact recipe (profile, steps and targets) and diagnostic window of at most 100 eligible earlier shots. Require an explicit UTC offset for chronological comparisons. Exclude simultaneous shots. Show physical measurements, per-metric sample counts, medians and signed differences. Reuse diagnostic phase intervals to open the underlying chart. Keep the recorded score, possible explanations and existing advice distinct. Link to tasting and user-confirmed experiments. Render source text as text nodes.

## 8.2 · Similarity

Scope search to the current source, with an explicit choice of recipe, batch, grinder, all, golden or local rating of at least 8/10. Search may include later extractions. It supplies comparisons only. Screen up to 24 candidates by fixed-scale distance on duration, pressure and flow means and deviations, mean head temperature, pouring time and temperature deviation. Require usable pressure, flow and temperature. Rerank on aligned 100 ms curves with the golden comparator. Show the best five with overlap, paired coverage and cross-recipe labels. Cache only immutable grids, bounded per server. Check source, revision and review before drawing an overlay.

Identical pressure, flow and temperature traces can still have distinct preinfusion boundaries. Similarity search adds the fraction of overlapping ticks with opposing recorded phases to the distance. Phase agreement counts only ticks with both phases known. Golden comparisons retain their existing scoring.

## 8.3 · Trend evidence

A read-only deployment snapshot had 390 eligible records across 40 recipes. 13 recipes covered at least eight shots (301 total), nine covered at least twelve. None had batch or grinder details. Show observational recipe history for incomplete settings, including unconfirmed batch dial defaults. Flag mixed settings before restricting drift signals to the latest consecutive run with the same known batch, grinder, normalized dial and recorded dose including provenance. Use at most 30 shots ending at the selected shot. Stop before tied UTC timestamps because shot IDs cannot establish extraction order.

Missing measurements stay missing. Below eight observations collect data. From eight show changes. From twelve require sustained displacement of rolling medians of five valid measurements beyond twice the baseline robust spread, practical floors and a matching Theil–Sen slope per shot. Expose the window and evidence for each metric. These are descriptive signals requiring confirmation on the machine.

## Verification

Exercise the standalone HTTP service and current SQLite views with synthetic histories, including eligibility changes, time offsets, missing metadata, noisy data, source isolation, stale revisions and repeated queries. Verify desktop and mobile paths in the container. Measure cold and warm search at deployment scale.
