from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from heapq import nsmallest
from statistics import mean, median, pstdev

from .features import EXTRACTOR_VERSION, FEATURE_SCHEMA_VERSION
from .profiles import is_maintenance
from .rules import DATA_COMPLETENESS_THRESHOLD
from .time_utils import parse_iso_datetime

MIN_TRAINING = 15
MIN_VALIDATION = 20
MIN_SAMPLES = MIN_TRAINING + MIN_VALIDATION
NEIGHBORS = 5
MAX_DISTANCE = 4.5
SCALE_FLOORS = (1.0, 0.1, 0.1, 0.1, 0.1, 0.3)


@dataclass(frozen=True)
class Sample:
    shot_id: str
    shot_timestamp: str
    extracted_at: datetime
    saved_at: datetime
    vector: tuple[float, ...]
    rating: float
    revision_id: int


def _vector(features: dict) -> tuple[float, ...] | None:
    pressure, flow, temperature = (features["series"][name] for name in ("pressure", "flow", "group_temperature"))
    for series in (pressure, flow, temperature):
        if (series["coverage_ratio"] or 0) < DATA_COMPLETENESS_THRESHOLD:
            return None
    values = (features["duration_seconds"], pressure["mean"], pressure["stddev"],
              flow["mean"], flow["stddev"], temperature["mean"])
    if all(value is not None and math.isfinite(value) for value in values) and values[0] > 0:
        return values
    return None


def history_samples(db: sqlite3.Connection, source: str, title: str, before: datetime) -> tuple[list[Sample], int, int]:
    rows = db.execute(
        """SELECT s.source_shot_id, s.shot_timestamp, s.state, s.rating, s.created_at, s.current_revision_id,
                  json_array_length(s.review_json, '$.issues') AS issues, f.features_json
           FROM current_reviews s
           JOIN source_shot_revisions r ON r.id = s.current_revision_id
           JOIN outcome_labels o ON o.revision_id = r.id
           LEFT JOIN shot_features f ON s.state = 'accepted' AND s.rating IS NOT NULL
                AND f.source_instance = s.source_instance AND f.source_shot_id = s.source_shot_id
                AND f.feature_input_hash = r.feature_input_hash AND f.extractor_version = ?
           WHERE s.source_instance = ? AND s.profile_title = ? AND s.soft_deleted_at IS NULL
             AND s.state != 'excluded' AND s.complete = 1 AND o.yield_status != 'invalid'
             AND (o.actual_yield IS NULL OR o.actual_yield > 0)""",
        (EXTRACTOR_VERSION, source, title),
    )
    samples = []
    stale = 0
    earlier = 0
    for row in rows:
        timestamp = parse_iso_datetime(row["shot_timestamp"])
        if timestamp is None or timestamp.tzinfo != before.tzinfo or timestamp >= before:
            continue
        earlier += 1
        if row["state"] == "stale" and row["rating"] is not None:
            stale += 1
        if not row["features_json"] or row["issues"]:
            continue
        saved_at = parse_iso_datetime(row["created_at"])
        try:
            telemetry = json.loads(row["features_json"])
        except ValueError:
            continue
        if not isinstance(telemetry, dict) or telemetry.get("schema_version") != FEATURE_SCHEMA_VERSION:
            continue
        vector = _vector(telemetry)
        if vector and saved_at and saved_at.tzinfo:
            samples.append(Sample(row["source_shot_id"], row["shot_timestamp"], timestamp, saved_at,
                                  vector, row["rating"], row["current_revision_id"]))
    samples.sort(key=lambda sample: (sample.saved_at, sample.shot_id))
    return samples, stale, earlier


def _nearest(samples: list[Sample], target: tuple[float, ...]) -> list[Sample]:
    columns = zip(*(sample.vector for sample in samples))
    scales = [max(floor, pstdev(column)) for floor, column in zip(SCALE_FLOORS, columns)]

    def distance(sample: Sample) -> float:
        return math.hypot(*((x - y) / scale for x, y, scale in zip(sample.vector, target, scales)))

    closest = nsmallest(NEIGHBORS, samples, key=distance)
    return closest if distance(closest[-1]) <= MAX_DISTANCE else []


def _score(neighbors: list[Sample]) -> float:
    return round(mean(sample.rating for sample in neighbors), 1)


def _validate(samples: list[Sample]) -> dict:
    errors = []
    baseline_errors = []
    window = min(30, len(samples) - MIN_TRAINING)
    for held_out in samples[-window:]:
        training = [sample for sample in samples if sample.saved_at < held_out.saved_at
                    and sample.extracted_at < held_out.extracted_at]
        if len(training) < MIN_TRAINING:
            continue
        neighbors = _nearest(training, held_out.vector)
        if neighbors:
            errors.append(abs(held_out.rating - _score(neighbors)))
            baseline_errors.append(abs(held_out.rating - median(sample.rating for sample in training)))
    return {
        "count": len(errors), "window": window, "minimum": MIN_VALIDATION,
        "wins": sum(error < baseline for error, baseline in zip(errors, baseline_errors)),
        "mae": round(mean(errors), 2) if errors else None,
        "median_mae": round(mean(baseline_errors), 2) if errors else None,
    }


def _reliable(validation: dict) -> bool:
    baseline = round(validation["median_mae"] * 100)
    error = round(validation["mae"] * 100)
    return (baseline - error >= 20 and 5 * error <= 4 * baseline
            and validation["wins"] * 10 >= validation["count"] * 7)


def _ineligible(shot: sqlite3.Row, review: dict, features: dict, complete: bool) -> str | None:
    if shot["soft_deleted_at"]:
        return "deleted"
    if review["state"] in ("excluded", "stale"):
        return review["state"]
    if (review["review"] or {}).get("issues"):
        return "issues"
    title = shot["profile_title"]
    if not title or not title.strip():
        return "unknown_profile"
    if is_maintenance(title):
        return "maintenance"
    weight = features["outcome"]["actual_yield"]
    if not complete or weight["status"] == "invalid" or weight["value"] == 0:
        return "incomplete"
    return None


def predict(db: sqlite3.Connection, shot: sqlite3.Row, review: dict, features: dict, complete: bool) -> tuple[dict, list[Sample]]:
    result = {"minimum": MIN_SAMPLES, "samples": 0, "earlier": 0, "stale": 0,
              "score": None, "validation": None, "neighbors": []}
    reason = _ineligible(shot, review, features, complete)
    if reason:
        return dict(result, status=reason), []
    timestamp = parse_iso_datetime(shot["shot_timestamp"])
    if timestamp is None:
        return dict(result, status="unknown_time"), []
    target = _vector(features)
    if target is None:
        return dict(result, status="incomplete"), []
    samples, stale, earlier = history_samples(db, shot["source_instance"], shot["profile_title"], timestamp)
    result.update(samples=len(samples), stale=stale, earlier=earlier)
    return _estimate(result, samples, target), samples


def progress(samples: list[Sample]) -> dict:
    if len(samples) < MIN_SAMPLES:
        return {"status": "collecting", "validation": None}
    if len({sample.rating for sample in samples}) == 1:
        return {"status": "uniform", "validation": None}
    validation = _validate(samples)
    if validation["count"] < MIN_VALIDATION:
        return {"status": "validating", "validation": validation}
    if not _reliable(validation):
        return {"status": "weak", "validation": validation}
    return {"status": "ready", "validation": validation}


def _estimate(result: dict, samples: list[Sample], target: tuple[float, ...]) -> dict:
    state = progress(samples)
    if state["status"] != "ready":
        return dict(result, status=state["status"], validation=state["validation"])
    validation = state["validation"]
    neighbors = _nearest(samples, target)
    if not neighbors:
        return dict(result, status="distant", validation=validation)
    return dict(result, status="ready", validation=validation, score=_score(neighbors), neighbors=[
        {"source_shot_id": sample.shot_id, "shot_timestamp": sample.shot_timestamp, "rating": sample.rating}
        for sample in neighbors
    ])
