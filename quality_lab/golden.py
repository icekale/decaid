from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from itertools import zip_longest
from statistics import mean, quantiles

from .features import review_curve

SCALES = {"pressure": 1.0, "flow": 0.5, "group_temperature": 1.0, "weight": 3.0}
REQUIRED = ("pressure", "flow", "group_temperature")


def _grid(shot: dict) -> list:
    curve, skipped = review_curve(shot)
    if skipped or not curve or not 1 <= curve[-1]["time"] <= 300:
        return []
    result = []
    index = 0
    for tick in range(int(curve[-1]["time"] * 10) + 1):
        t = tick / 10
        while index + 2 < len(curve) and curve[index + 1]["time"] <= t:
            index += 1
        a, b = curve[index:index + 2]
        interval = b["time"] - a["time"]
        exact = next((point for point in (a, b) if point["time"] == t), None)
        row = {"time": t, "phase": (exact or a)["phase"]}
        if exact:
            row.update({k: exact[k] for k in SCALES if exact[k] is not None and abs(exact[k]) < 10000})
        elif not b["break_before"] and interval <= 0.8 and a["phase"] == b["phase"]:
            for key in SCALES:
                x, y = a[key], b[key]
                if x is not None and y is not None and max(abs(x), abs(y)) < 10000:
                    row[key] = x + (y - x) * (t - a["time"]) / interval
        result.append(row)
    return result


def _similarity(errors: dict, penalty: float = 0) -> float:
    distance = mean(errors[key] / SCALES[key] for key in REQUIRED) + penalty
    return round(100 / (1 + distance), 1)


def compare(current: list, reference: list, *, phase_aware: bool = False) -> dict | None:
    overlap = min(len(current), len(reference))
    longest = max(len(current), len(reference))
    if not overlap or overlap < 0.6 * longest:
        return None
    differences = defaultdict(list)
    phases = defaultdict(lambda: defaultdict(list))
    counts = defaultdict(int)
    mismatched = 0
    for a, b in zip(current, reference):
        phase = a["phase"] if a["phase"] == b["phase"] else None
        if phase:
            counts[phase] += 1
        elif a["phase"] and b["phase"]:
            mismatched += 1
        for key in SCALES:
            if key in a and key in b:
                error = abs(a[key] - b[key])
                differences[key].append(error)
                if phase:
                    phases[phase][key].append(error)
    if any(len(differences[key]) < 0.8 * overlap for key in REQUIRED):
        return None
    metrics = {k: round(mean(v), 3) for k, v in differences.items() if len(v) >= 0.8 * overlap}
    errors = {phase: {k: round(mean(v), 3) for k, v in data.items() if len(v) >= max(5, 0.8 * counts[phase])}
              for phase, data in phases.items()}
    paired = sum(counts.values()) + mismatched
    penalty = 1 - overlap / longest
    if phase_aware:
        penalty += mismatched / overlap
    return {"similarity": _similarity(metrics, penalty), "seconds": (overlap - 1) / 10,
            "phase_agreement": round(1 - mismatched / paired, 4) if paired else None,
            "coverage": round(min(len(differences[k]) for k in REQUIRED) / overlap, 4),
            "overlap": round(overlap / longest, 4),
            "metrics": metrics, "phases": errors,
            "channels": {k: round(100 / (1 + v / SCALES[k]), 1) for k, v in metrics.items()},
            "phase_similarity": {phase: _similarity(data) for phase, data in errors.items() if data.keys() >= set(REQUIRED)}}


def _band(grids: list) -> list:
    result = []
    if len(grids) < 3:
        return result
    for tick, points in enumerate(zip_longest(*grids)):
        if sum(p is not None for p in points) < 3:
            break
        row = {"time": tick / 10}
        for key in SCALES:
            values = [p[key] for p in points if p and key in p]
            if len(values) >= 3:
                limits = quantiles(values, n=10, method="inclusive")
                row[key] = [round(limits[0], 3), round(limits[-1], 3)]
        result.append(row)
    return result


def _identity(row: sqlite3.Row) -> dict:
    return {key: row[key] for key in ("source_shot_id", "shot_timestamp", "rating", "current_revision_id", "version")}


def _curve(db: sqlite3.Connection, row: sqlite3.Row) -> list:
    raw = db.execute("SELECT canonical_json FROM source_shot_revisions WHERE id=?", (row["current_revision_id"],)).fetchone()[0]
    return _grid(json.loads(raw))


def _duration_deltas(db: sqlite3.Connection, current: int, reference: int) -> dict:
    rows = db.execute("SELECT revision_id, summary FROM curve_index WHERE revision_id IN (?, ?)", (current, reference))
    summaries = {revision: json.loads(summary) for revision, summary in rows}
    deltas = {}
    for key in ("duration", "preinfusion", "pouring"):
        a, b = summaries[current][key], summaries[reference][key]
        deltas[key] = round(a - b, 6) if a is not None and b is not None else None
    return deltas


def match(db: sqlite3.Connection, source: str, key: str, *, preview: bool = False) -> dict:
    selected = db.execute("SELECT * FROM lab_shots WHERE source_instance=? AND source_shot_id=?", (source, key)).fetchone()
    if selected is None:
        raise KeyError(key)
    result = {**_identity(selected), "source_instance": source, "count": 0, "band": [], "nearest": []}
    if not selected["eligible"]:
        return dict(result, status="skipped")
    if not selected["lot"]:
        return dict(result, status="missing_batch")
    rows = db.execute("""SELECT source_shot_id, shot_timestamp, rating, current_revision_id, version, golden
                         FROM lab_shots WHERE source_instance=? AND lot=? AND recipe=?
                         AND source_shot_id != ? AND eligible AND (golden=1 OR ?=0)
                         ORDER BY coalesce(shot_timestamp_utc,shot_timestamp) DESC, source_shot_id""",
                      (source, selected["lot"], selected["recipe"], key, preview)).fetchall()
    favorites = [row for row in rows if row["golden"]]
    self_reference = selected["golden"] and selected["state"] == "accepted"
    if not favorites and (preview or not self_reference):
        return dict(result, status="empty")
    current = _curve(db, selected)
    if compare(current, current) is None:
        return dict(result, status="insufficient")
    anchor = current
    grids = []
    for row in favorites:
        grid = _curve(db, row)
        comparison = compare(current, grid)
        if comparison is None:
            continue
        if not grids:
            result.update(reference=_identity(row), comparison=comparison)
            if preview:
                return dict(result, status="ready", count=1)
            comparison["duration_delta_seconds"] = _duration_deltas(
                db, selected["current_revision_id"], row["current_revision_id"]
            )
            anchor = grid
        grids.append(grid)
        if len(grids) == 20:
            break
    if not grids and not self_reference:
        return dict(result, status="insufficient")
    result.update(status="ready" if grids else "reference", count=len(grids), band=_band(grids))
    nearby = []
    for row in rows:
        if row["golden"]:
            continue
        score = compare(_curve(db, row), anchor)
        if score:
            nearby.append(dict(_identity(row), similarity=score["similarity"]))
    result["nearest"] = sorted(nearby, key=lambda item: item["similarity"], reverse=True)[:5]
    return result
