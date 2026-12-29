from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from . import advice, prediction, store
from .profiles import display_name, is_maintenance
from .time_utils import parse_iso_datetime, utc_now

TRIAL_ALPHA = 0.05
TRIAL_MEDIAN_GAIN = 1

_GAPS = """
SELECT count(*) AS eligible,
       coalesce(sum(s.rating IS NULL), 0) AS unrated_eligible,
       coalesce(sum(nullif(trim(s.lot), '') IS NULL), 0) AS missing_batch,
       coalesce(sum(nullif(trim(s.mill), '') IS NULL), 0) AS missing_grinder,
       coalesce(sum(nullif(trim(s.dial), '') IS NULL), 0) AS missing_dial,
       coalesce(sum(s.shot_timestamp_utc IS NULL), 0) AS no_offset_time,
       coalesce(sum(json_extract(s.review_json, '$.dose_g') IS NULL AND (coalesce(o.actual_dose_weight, 0) <= 0
           OR o.actual_dose_weight = json_extract(r.canonical_json, '$.workflow.context.targetDoseWeight'))), 0)
           AS missing_measured_dose,
       coalesce(sum(json_extract(s.review_json, '$.yield_g') IS NULL AND coalesce(o.actual_yield, 0) <= 0), 0)
           AS missing_measured_yield
FROM lab_shots s
JOIN source_shot_revisions r ON r.id = s.current_revision_id
JOIN outcome_labels o ON o.revision_id = s.current_revision_id
WHERE s.source_instance = ? AND s.soft_deleted_at IS NULL AND s.eligible
"""

_SOURCE_ENJOYMENT = """
SELECT s.source_shot_id FROM lab_shots s JOIN outcome_labels o ON o.revision_id = s.current_revision_id
WHERE s.source_instance = ? AND s.soft_deleted_at IS NULL AND s.eligible AND s.rating IS NULL
  AND o.enjoyment > 0 AND o.enjoyment <= 10
"""


def _gaps(db: sqlite3.Connection, source: str, unconfirmed: int) -> dict[str, int]:
    row = db.execute(_GAPS, (source,)).fetchone()
    stale = db.execute("SELECT count(*) FROM lab_shots WHERE source_instance = ? AND soft_deleted_at IS NULL "
                       "AND state = 'stale'", (source,)).fetchone()[0]
    return {**dict(row), "stale": stale, "source_enjoyment_unconfirmed": unconfirmed}


def _tuning(db: sqlite3.Connection, source: str) -> dict[str, Any]:
    rows = db.execute(
        """SELECT count(*) AS n FROM lab_shots
           WHERE source_instance = ? AND soft_deleted_at IS NULL AND eligible AND rating IS NOT NULL
             AND nullif(trim(lot), '') IS NOT NULL AND nullif(trim(mill), '') IS NOT NULL
             AND nullif(trim(dial), '') IS NOT NULL
           GROUP BY lot, mill, dial""",
        (source,),
    ).fetchall()
    return {"min_group": advice.MIN_GROUP, "median_gain": TRIAL_MEDIAN_GAIN, "alpha": TRIAL_ALPHA,
            "groups": len(rows), "groups_with_minimum": sum(row["n"] >= advice.MIN_GROUP for row in rows)}


def _progress(samples: list[prediction.Sample], stale: int) -> dict[str, Any]:
    state = prediction.progress(samples)
    return {"status": state["status"], "samples": len(samples), "stale": stale, "validation": state["validation"]}


def _profile(db: sqlite3.Connection, source: str, title: str, rows: list[sqlite3.Row], now: datetime) -> dict[str, Any]:
    rated = [row for row in rows if row["rating"] is not None]
    offset_rated = sum(row["shot_timestamp_utc"] is not None for row in rated)
    samples, stale, _ = prediction.history_samples(db, source, title, now)
    entry: dict[str, Any] = {
        "profile": title, "profile_display": display_name(title) or title,
        "eligible_shots": len(rows), "rated_shots": len(rated),
        "offset_rated": offset_rated, "local_rated": len(rated) - offset_rated,
        "next": _progress(samples, stale), "reference": None,
    }
    dated = [row for row in rows if row["shot_timestamp_utc"] is not None]
    if dated:
        latest = max(dated, key=lambda row: (parse_iso_datetime(row["shot_timestamp_utc"]), row["source_shot_id"]))
        estimate = store.prediction_for(db, source, latest["source_shot_id"])
        entry["reference"] = {"source_shot_id": latest["source_shot_id"], "shot_timestamp": latest["shot_timestamp_utc"],
                              "status": estimate["status"], "samples": estimate["samples"], "earlier": estimate["earlier"],
                              "stale": estimate["stale"], "validation": estimate["validation"]}
    return entry


def summary(db: sqlite3.Connection, source: str) -> dict[str, Any]:
    now = utc_now()
    rows = db.execute(
        """SELECT profile_title, source_shot_id, shot_timestamp_utc, rating FROM lab_shots
           WHERE source_instance = ? AND soft_deleted_at IS NULL AND eligible AND profile_title IS NOT NULL""",
        (source,),
    ).fetchall()
    by_title: dict[str, list] = {}
    for row in rows:
        title = row["profile_title"]
        if title.strip() and not is_maintenance(title):
            by_title.setdefault(title, []).append(row)
    profiles = [_profile(db, source, title, items, now)
                for title, items in sorted(by_title.items(), key=lambda pair: (-len(pair[1]), pair[0]))]
    unconfirmed = [row[0] for row in db.execute(_SOURCE_ENJOYMENT, (source,))]
    return {"source_instance": source, "minimum": prediction.MIN_SAMPLES, "profiles": profiles,
            "tuning": _tuning(db, source), "gaps": _gaps(db, source, len(unconfirmed)),
            "source_enjoyment_ids": unconfirmed}
