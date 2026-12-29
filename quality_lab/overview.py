from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import advice, diagnostics, golden, insights, sessions
from .features import EXTRACTOR_VERSION
from .profiles import display_name
from .time_utils import local_datetime

_MEASUREMENT_QUERY = """
       s.source_shot_id, s.current_revision_id, s.version, s.state, s.shot_timestamp,
       s.profile_title, s.recipe, s.eligible, s.lot, s.bean_name, s.coffee, s.roaster, s.mill, s.dial,
       s.actual_dose_weight, s.actual_yield, s.duration_seconds, s.rating, s.golden, s.linked_batch, s.setting,
       json_extract(c.summary, '$.resistance') AS resistance,
       s.review_json, s.consistency, s.pressure_mae, s.flow_mae,
       json_extract(f.features_json, '$.series.pressure.mean') AS pressure,
       json_extract(f.features_json, '$.series.flow.mean') AS flow,
       json_extract(f.features_json, '$.series.group_temperature.mean') AS temperature,
       CASE WHEN json_extract(f.features_json, '$.targets.target_yield.valid') THEN
           json_extract(f.features_json, '$.targets.target_yield.value') END AS target_yield
FROM lab_shots s JOIN source_shot_revisions r ON r.id=s.current_revision_id
JOIN curve_index c ON c.revision_id=s.current_revision_id
LEFT JOIN shot_features f ON f.source_instance=s.source_instance AND f.source_shot_id=s.source_shot_id
    AND f.feature_input_hash=r.feature_input_hash AND f.extractor_version=? AND json_valid(f.features_json)
WHERE s.source_instance=? AND s.soft_deleted_at IS NULL
"""
MEASUREMENTS = """SELECT CASE WHEN json_extract(f.features_json, '$.targets.target_dose_weight.valid') THEN
                  json_extract(f.features_json, '$.targets.target_dose_weight.value') END AS target_dose,
""" + _MEASUREMENT_QUERY
REPORT_MEASUREMENTS = "SELECT s.shot_timestamp_utc, c.summary, ? AS target_dose," + _MEASUREMENT_QUERY


def measurement(row: sqlite3.Row) -> dict:
    metrics = insights._metrics(row)
    dose, source = advice.recorded_dose(metrics["manual_dose_g"], metrics["actual_dose_weight"], row["target_dose"])
    weight = metrics["manual_yield_g"]
    if weight is None:
        weight = metrics["actual_yield"]
    result = {key: row[key] for key in ("source_shot_id", "current_revision_id", "version", "state", "shot_timestamp",
                                         "recipe", "duration_seconds", "pressure", "flow", "temperature", "consistency",
                                         "target_dose", "target_yield", "coffee", "roaster", "resistance")}
    return dict(result, eligible=bool(row["eligible"]), profile=display_name(row["profile_title"]),
                batch=row["lot"], bean=row["bean_name"] or row["coffee"], grinder=row["mill"], setting=row["dial"],
                rating=metrics["rating"], golden=bool(row["golden"] and row["eligible"]), dose_g=dose, dose_source=source,
                yield_g=weight, ratio=insights._ratio(weight, dose))


def _groups(items: list[dict]) -> list[dict]:
    contexts = {}
    for row in items:
        key = (row["recipe"], row["coffee"], row["roaster"], row["grinder"], row["setting"])
        contexts.setdefault(key, []).append(row)

    groups = []
    for (_, coffee, _, grinder, setting), rows in contexts.items():
        uncertain = not (coffee and grinder and setting)
        segments = []
        group = []
        for row in rows:
            if not row["eligible"] or row["batch"] or not row["day"]:
                group = []
                continue
            stamp = datetime.fromisoformat(row["day"])
            if not group or previous - stamp > timedelta(days=2) or start - stamp > timedelta(days=14):
                group = []
                segments.append(group)
                start = stamp
            previous = stamp
            group.append(row["source_shot_id"])
        groups.extend({"ids": ids, "uncertain": uncertain} for ids in segments if len(ids) >= 2)
    return groups


def _golden_priorities(db: sqlite3.Connection, items: list[dict]) -> None:
    groups = {}
    for item in items:
        if item["eligible"] and item["batch"] and (item["golden"] or item["rating"] is None):
            groups.setdefault((item["recipe"], item["batch"]), []).append(item)
    for group in groups.values():
        anchor = next((item for item in group if item["golden"]), None)
        if not anchor:
            continue
        reference = golden._curve(db, anchor)
        for item in group:
            if not item["golden"]:
                result = golden.compare(golden._curve(db, item), reference)
                if result:
                    item["similarity"] = result["similarity"]


def today(timezone: str) -> str:
    return datetime.now(ZoneInfo(timezone)).date().isoformat()


def overview(db: sqlite3.Connection, source: str, timezone: str) -> dict:
    zone = ZoneInfo(timezone)
    reports = {r["source_shot_id"]: r for r in diagnostics.analyze(db, source)["items"]}
    items = []
    rows = db.execute(MEASUREMENTS + " ORDER BY s.shot_timestamp_utc DESC, s.shot_timestamp DESC, s.source_shot_id",
                      (EXTRACTOR_VERSION, source))
    for row in rows:
        item = measurement(row)
        local = local_datetime(item["shot_timestamp"], zone)
        report = reports.get(item["source_shot_id"], {})
        flags = sorted({event["kind"] for event in report.get("events", [])})
        review = json.loads(row['review_json'] or '{}') if item['state'] == 'accepted' else {}
        items.append(dict(item, day=local.date().isoformat() if local else None,
                          satisfaction=review.get('satisfaction'), next_action=review.get('next_action'),
                          palate=review.get('palate', []),
                          preference=review.get('preference'), previous_shot_id=review.get('previous_shot_id'),
                          previous_revision_id=review.get('previous_revision_id'),
                          inferred_grind=advice.dial_details(row)['inferred_grind'],
                          local_time=local.isoformat() if local else None, flags=flags,
                          attention=report.get("status") == "attention"))
    _golden_priorities(db, items)
    active = db.execute("""SELECT b.details FROM bean_selection a JOIN bean_batches b
                           ON b.source_instance=a.source_instance AND b.batch=a.active
                           WHERE a.source_instance=?""", (source,)).fetchone()
    return {"source_instance": source, "timezone": timezone, "today": today(timezone),
            "items": items, "groups": _groups(items), "sessions": sessions.snapshot(db, source),
            "active": json.loads(active[0]) if active else None}
