from __future__ import annotations

import json
import math
import sqlite3
from collections import OrderedDict
from heapq import nsmallest
from threading import Lock

from . import advice, golden, prediction
from .features import EXTRACTOR_VERSION, FEATURE_SCHEMA_VERSION
from .profiles import display_name

SCOPES = ("recipe", "batch", "grinder", "all", "golden", "high")
SCALES = (*prediction.SCALE_FLOORS, 1.2, 0.25)
SHORTLIST = 24
RESULTS = 5


class GridCache:
    def __init__(self):
        self.grids = OrderedDict()
        self.lock = Lock()

    def curve(self, db: sqlite3.Connection, row: sqlite3.Row) -> list:
        key = (row["source_instance"], row["current_revision_id"], row["canonical_hash"])
        with self.lock:
            if key in self.grids:
                self.grids.move_to_end(key)
                return self.grids[key]
        grid = golden._curve(db, row)
        with self.lock:
            self.grids[key] = grid
            if len(self.grids) > 64:
                self.grids.popitem(last=False)
        return grid


def _vector(row: sqlite3.Row) -> tuple | None:
    if not row["features_json"]:
        return None
    features = json.loads(row["features_json"])
    if not isinstance(features, dict) or features.get("schema_version") != FEATURE_SCHEMA_VERSION:
        return None
    try:
        base = prediction._vector(features)
        extra = (features["phases"]["pouring_seconds"], features["series"]["group_temperature"]["stddev"])
        if not base or not all(math.isfinite(value) for value in extra):
            return None
        vector = tuple(value / scale for value, scale in zip((*base, *extra), SCALES))
    except (KeyError, TypeError, OverflowError):
        return None
    return vector if all(map(math.isfinite, vector)) else None


_QUERY = """
SELECT s.source_instance, s.source_shot_id, s.current_revision_id, s.version, s.shot_timestamp, s.eligible,
       s.recipe, s.lot, s.mill, s.dial, s.rating, s.profile_title, s.duration_seconds, r.canonical_hash,
       s.setting, s.review_json, f.features_json
FROM lab_shots s JOIN source_shot_revisions r ON r.id=s.current_revision_id
LEFT JOIN shot_features f ON f.source_instance=s.source_instance AND f.source_shot_id=s.source_shot_id
    AND f.feature_input_hash=r.feature_input_hash AND f.extractor_version=? AND json_valid(f.features_json)
WHERE s.source_instance=?
"""


def search(db: sqlite3.Connection, source: str, key: str, scope: str, cache: GridCache) -> dict:
    args = (EXTRACTOR_VERSION, source, key)
    selected = db.execute(_QUERY + " AND s.source_shot_id=?", args).fetchone()
    if selected is None:
        raise KeyError(key)
    result = dict(golden._identity(selected), source_instance=source, scope=scope, items=[], screened=0)
    if not selected["eligible"]:
        return dict(result, status="ineligible")
    vector = _vector(selected)
    if vector is None:
        return dict(result, status="insufficient")
    query = _QUERY + " AND s.source_shot_id!=? AND s.eligible"
    column = {"recipe": "recipe", "batch": "lot", "grinder": "mill"}.get(scope)
    if column:
        if not selected[column]:
            return dict(result, status="missing_" + scope)
        query += f" AND s.{column}=?"
        args += (selected[column],)
    elif scope == "golden":
        query += " AND s.golden=1 AND s.state='accepted'"
    elif scope == "high":
        query += " AND s.rating>=8 AND s.state='accepted'"
    rows = db.execute(query + " ORDER BY s.shot_timestamp_utc DESC, s.source_shot_id", args)
    candidates = ((math.dist(vector, other), row) for row in rows if (other := _vector(row)) is not None)
    closest = nsmallest(SHORTLIST, candidates, key=lambda pair: pair[0])
    if not closest:
        return dict(result, status="empty")
    result["screened"] = len(closest)
    current = cache.curve(db, selected)
    matches = []
    for _, row in closest:
        comparison = golden.compare(current, cache.curve(db, row), phase_aware=True)
        if comparison is None:
            continue
        matches.append(dict(golden._identity(row), profile=display_name(row["profile_title"]),
                            same_recipe=row["recipe"] == selected["recipe"], **advice.dial_details(row),
                            duration=row["duration_seconds"], similarity=comparison["similarity"],
                            overlap=comparison["overlap"], coverage=comparison["coverage"],
                            phase_agreement=comparison["phase_agreement"]))
    matches.sort(key=lambda item: item["similarity"], reverse=True)
    return dict(result, status="ready" if matches else "insufficient", items=matches[:RESULTS])
