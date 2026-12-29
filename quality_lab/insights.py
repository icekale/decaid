from __future__ import annotations

import json
import math
import sqlite3
import statistics
from heapq import nlargest

from .features import EXTRACTOR_VERSION
from .profiles import is_maintenance
from .time_utils import parse_iso_datetime, to_utc_iso

MIN_SAMPLES = 5
_INDEX = """
    SELECT current_revision_id, source_shot_id, shot_timestamp, profile_title, state, rating, review_json, duration_seconds,
           actual_dose_weight, actual_yield, consistency, pressure_mae, flow_mae
    FROM current_reviews LEFT JOIN outcome_labels ON revision_id = current_revision_id
    WHERE source_instance = ?
"""


def _ratio(weight: float | None, dose: float | None) -> float | None:
    if not weight or not dose:
        return None
    value = weight / dose
    return value if math.isfinite(value) else None


def _metrics(row: sqlite3.Row) -> dict:
    dose = row["actual_dose_weight"]
    weight = row["actual_yield"]
    dose = dose if dose and dose > 0 else None
    weight = weight if weight and weight > 0 else None
    manual = json.loads(row["review_json"]) if row["state"] == "accepted" else {}
    return {
        "duration_seconds": row["duration_seconds"],
        "actual_dose_weight": dose,
        "actual_yield": weight,
        "ratio": _ratio(weight, dose),
        "consistency": row["consistency"],
        "pressure_mae": row["pressure_mae"],
        "flow_mae": row["flow_mae"],
        "rating": row["rating"] if row["state"] == "accepted" else None,
        "manual_dose_g": manual.get("dose_g"),
        "manual_yield_g": manual.get("yield_g"),
        "manual_ratio": _ratio(manual.get("yield_g"), manual.get("dose_g")),
        "manual_tds": manual.get("tds"),
        "manual_ey": manual.get("ey"),
    }


def _summary(values: list[float]) -> dict:
    result = {"count": len(values), "mean": statistics.mean(values) if values else None}
    if len(values) >= MIN_SAMPLES:
        low, median, high = statistics.quantiles(values, n=4, method="inclusive")
        if all(math.isfinite(n) for n in (low, median, high)):
            result.update(low=low, median=median, high=high)
    return result


def _prior_shots(db: sqlite3.Connection, source: str, current: sqlite3.Row,
                 window: int, accepted_only: bool) -> list[dict]:
    title = current["profile_title"]
    before = parse_iso_datetime(current["shot_timestamp"])
    if not title or not title.strip() or is_maintenance(title) or before is None:
        return []
    query = _INDEX + """ AND profile_title = ? AND soft_deleted_at IS NULL AND complete = 1
                         AND state IN ('accepted', 'pending') AND (state = 'accepted' OR ? = 0)
                         AND coalesce(json_array_length(review_json, '$.issues'), 0) = 0
                         AND yield_status != 'invalid' AND (actual_yield IS NULL OR actual_yield > 0)"""
    args = (source, title, accepted_only)
    if before.tzinfo:
        selected = db.execute(query + """ AND shot_timestamp_utc < ?
                               ORDER BY shot_timestamp_utc DESC, source_shot_id DESC LIMIT ?""",
                              (*args, to_utc_iso(before), window)).fetchall()
    else:
        rows = db.execute(query + " AND shot_timestamp_utc IS NULL", args)
        earlier = ((stamp, row["source_shot_id"], row) for row in rows
                   if (stamp := parse_iso_datetime(row["shot_timestamp"])) is not None
                   and stamp.tzinfo is None and stamp < before)
        selected = [row for _, _, row in nlargest(window, earlier)]
    targets = db.execute(
        """SELECT r.id, CASE WHEN json_valid(f.features_json) THEN
                  json_extract(f.features_json, '$.targets.target_dose_weight.value') END
           FROM json_each(?) ids JOIN source_shot_revisions r ON r.id = ids.value
           JOIN shot_features f ON f.source_instance = r.source_instance AND f.source_shot_id = r.source_shot_id
             AND f.feature_input_hash = r.feature_input_hash AND f.extractor_version = ?""",
        (json.dumps([row["current_revision_id"] for row in selected]), EXTRACTOR_VERSION),
    )
    doses = dict(targets)
    return [{"source_shot_id": row["source_shot_id"], "shot_timestamp": row["shot_timestamp"], "metrics": _metrics(row),
             "dose_matches_target": bool(row["actual_dose_weight"] and
                                         row["actual_dose_weight"] == doses.get(row["current_revision_id"]))}
            for row in reversed(selected)]


def analyze(db: sqlite3.Connection, source: str, shot_id: str, window: int, accepted_only: bool) -> dict:
    current = db.execute(_INDEX + " AND source_shot_id = ?", (source, shot_id)).fetchone()
    metrics = _metrics(current)
    shots = _prior_shots(db, source, current, window, accepted_only)
    summaries = {}
    for key in metrics:
        values = [s["metrics"][key] for s in shots if s["metrics"][key] is not None]
        summaries[key] = _summary(values)
    return {"metrics": metrics, "baseline": {
        "window": window, "accepted_only": accepted_only, "minimum": MIN_SAMPLES,
        "dose_matches_target_count": sum(item["dose_matches_target"] for item in shots),
        "shots": shots, "metrics": summaries,
    }}
