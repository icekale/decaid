from __future__ import annotations

import json
import sqlite3
from itertools import combinations
from statistics import median

from . import advice, diagnostics, overview
from .features import EXTRACTOR_VERSION, _finite_number

OBSERVATIONS = 8
TREND_WINDOW = 30
ROLLING = 5
MEAN_FLOW_FLOOR = 0.3
TREND_METRICS = ("duration", "resistance", "flow", "pressurization", "temperature_mae", "yield_delta")
REPORT_METRICS = ("duration", "preinfusion", "pouring", "pressurization", "pressure", "flow", "resistance",
                  "temperature", "temperature_mae", "yield_delta")


def _point(row: sqlite3.Row) -> dict:
    item = overview.measurement(row)
    values = diagnostics.summary(row)
    values.update(pressure=_finite_number(item["pressure"]), flow=_finite_number(item["flow"]))
    for key in REPORT_METRICS:
        if values[key] is not None and abs(values[key]) > 1e6:
            values[key] = None
    dial = row["dial"]
    inferred = bool(dial and not row["setting"] and not json.loads(row["review_json"] or "{}").get("grind_setting"))
    return dict(item, values=values, utc=row["shot_timestamp_utc"], inferred_grind=inferred,
                setting=advice._dial(dial.strip()) if dial else None)


def _setup(point: dict) -> tuple:
    return (point["batch"], point["grinder"], point["setting"], not point["inferred_grind"],
            point["dose_g"], point["dose_source"])


def _trend_metric(points: list[dict], key: str, controlled: bool) -> dict:
    samples = [(i, row[key]) for i, row in enumerate(points) if row[key] is not None]
    count = len(samples)
    if count < OBSERVATIONS:
        return {"status": "collecting", "samples": count}
    slope = median((b - a) / (j - i) for (i, a), (j, b) in combinations(samples, 2))
    values = [v for _, v in samples]
    start = median(values[:ROLLING])
    mad = median(abs(v - start) for v in values[:ROLLING])
    floor = MEAN_FLOW_FLOOR if key == "flow" else diagnostics.METRICS[key][0]
    threshold = 2 * max(floor, 1.4826 * mad)
    recent = [median(values[i - ROLLING:i]) for i in range(count - 2, count + 1)]
    status = "observation"
    if controlled and count >= diagnostics.MINIMUM and all(p[key] is not None for p in points[-3:]):
        status = "steady"
        if slope > 0 and min(recent) - start > threshold:
            status = "rising"
        elif slope < 0 and start - max(recent) > threshold:
            status = "falling"
    return dict(status=status, samples=count, start=round(start, 3), end=round(recent[-1], 3),
                mad=round(mad, 3), threshold=round(threshold, 3), slope=round(slope, 4))


def _trend(recent: list[dict]) -> dict:
    current = recent[0]
    setup = _setup(current)
    controlled = all(setup) and current["dose_source"] != "target"
    window = recent[:TREND_WINDOW]
    mixed = any(_setup(p) != setup for p in window)
    ambiguous_time = False
    points = []
    for i, item in enumerate(window):
        if i + 1 < len(recent) and item["utc"] == recent[i + 1]["utc"]:
            ambiguous_time = True
            break
        if controlled and _setup(item) != setup:
            break
        point = {key: item[key] for key in ("source_shot_id", "shot_timestamp", "current_revision_id", "version",
                                             "batch", "grinder", "setting", "inferred_grind", "dose_g", "dose_source")}
        point.update({key: item["values"][key] for key in TREND_METRICS})
        points.append(point)
    points.reverse()
    return {"scope": "setup" if controlled else "recipe", "mixed": mixed, "ambiguous_time": ambiguous_time,
            "points": points, "minimum": diagnostics.MINIMUM, "observations": OBSERVATIONS, "rolling": ROLLING,
            "metrics": {key: _trend_metric(points, key, controlled) for key in TREND_METRICS}}


def analyze(db: sqlite3.Connection, source: str, revision: int, recipe_dose: float | None) -> dict:
    args = (recipe_dose, EXTRACTOR_VERSION, source)
    row = db.execute(overview.REPORT_MEASUREMENTS + " AND s.current_revision_id=?", (*args, revision)).fetchone()
    if not row or not row["eligible"]:
        return {"status": "ineligible"}
    if not row["shot_timestamp_utc"]:
        return {"status": "unknown_time"}
    current = _point(row)
    prior = db.execute(overview.REPORT_MEASUREMENTS + """
        AND s.eligible AND s.recipe=? AND s.shot_timestamp_utc < ?
        ORDER BY s.shot_timestamp_utc DESC, s.source_shot_id DESC LIMIT ?""",
        (*args, row["recipe"], row["shot_timestamp_utc"], diagnostics.WINDOW))
    history = [_point(r) for r in prior]
    metrics = {}
    for key in REPORT_METRICS:
        value = current["values"][key]
        samples = [p["values"][key] for p in history if p["values"][key] is not None]
        typical = median(samples) if samples else None
        delta = value - typical if value is not None and typical is not None else None
        metrics[key] = {"value": round(value, 3) if value is not None else None, "samples": len(samples),
                        "median": round(typical, 3) if typical is not None else None,
                        "delta": round(delta, 3) if delta is not None else None}
    return {"status": "ready", "samples": len(history), "rating": current["rating"], "metrics": metrics,
            "dose_g": current["dose_g"], "dose_source": current["dose_source"], "yield_g": current["yield_g"],
            "segments": current["values"]["segments"], "trend": _trend([current, *history[:TREND_WINDOW]])}
