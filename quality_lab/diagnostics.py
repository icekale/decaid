from __future__ import annotations

import json
import sqlite3
from bisect import bisect_left, insort
from collections import Counter, defaultdict, deque
from itertools import groupby
from statistics import mean, median

from .advice import INTERRUPTIONS
from .canonical import canonical_json, sha256_hex
from .features import _finite_number, review_curve
from .profiles import display_name, is_maintenance
from .time_utils import parse_iso_datetime

VERSION = "anomaly-v2"
MINIMUM = 12
WINDOW = 100
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS curve_index (
    revision_id INTEGER PRIMARY KEY REFERENCES source_shot_revisions(id),
    rule_version TEXT NOT NULL, recipe TEXT, summary TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS curve_recipe ON curve_index(recipe);
"""

METRICS = {
    "duration": (1.5, "timing"), "preinfusion": (0.7, "timing"), "pouring": (1.2, "timing"),
    "pressure_mae": (0.25, "hydraulics"), "flow_mae": (0.3, "hydraulics"),
    "resistance": (0.5, "hydraulics"), "temperature": (0.45, "temperature"),
    "temperature_sd": (0.25, "temperature"), "temperature_mae": (0.45, "temperature"),
    "pressurization": (1, "timing"), "yield_delta": (1.5, "scale"),
}


def _recipe(shot: dict, features: dict, curve: list) -> str | None:
    workflow = shot.get("workflow") or {}
    if not isinstance(workflow, dict):
        return None
    profile = workflow.get("profile")
    if not isinstance(profile, dict) or not curve or shot.get("stopReason") in INTERRUPTIONS:
        return None
    title = profile.get("title")
    if not isinstance(title, str) or not title.strip() or is_maintenance(title):
        return None
    if profile.get("beverage_type", "espresso") != "espresso" or not features["profile"]["available"]:
        return None
    if not features["duration_seconds"] or not features["phases"]["pouring_seconds"]:
        return None
    if any((features["series"][key]["coverage_ratio"] or 0) < 0.8 for key in ("pressure", "flow", "group_temperature")):
        return None
    context = workflow.get("context")
    context = context if isinstance(context, dict) else {}
    targets = [context.get(k) for k in ("targetDoseWeight", "targetYield", "targetWaterVolume")]
    return sha256_hex(canonical_json([title, profile["steps"], targets]))


def _events(curve: list) -> list:
    found = {}
    low_flow_events = []
    low_flow = None
    missing = None
    seen_weight = False
    for before, point in zip(curve, curve[1:]):
        t = point["time"]
        delta = t - before["time"]
        if point["break_before"] or delta > 0.8 or point["phase"] != "pouring" or t < 0.5:
            low_flow = missing = None
            continue
        weight = point["weight"]
        if weight is not None and abs(weight) < 10000:
            if weight < -3:
                found.setdefault("scale_negative", {"start": before["time"], "end": t, "value": round(weight, 2)})
            if missing is not None and t - missing >= 2:
                found.setdefault("scale_gap", {"start": missing, "end": t, "value": round(t - missing, 2)})
            if before["weight"] is not None and abs(before["weight"]) < 10000:
                change = weight - before["weight"]
                if change < -3 or change > max(6, 10 * delta):
                    found.setdefault("scale_jump", {"start": before["time"], "end": t, "value": round(change, 2)})
            seen_weight = True
            missing = None
        elif seen_weight and missing is None:
            missing = t
        pressure, flow = point["pressure"], point["flow"]
        if pressure is not None and flow is not None and 7 <= pressure <= 16 and 0 <= flow < 0.35:
            if low_flow is None:
                low_flow = t
            if t - low_flow >= 2:
                if not low_flow_events or low_flow_events[-1]["start"] != low_flow:
                    low_flow_events.append({"kind": "low_flow", "start": low_flow})
                low_flow_events[-1].update(end=t, value=round(flow, 2), pressure=round(pressure, 2))
        else:
            low_flow = None
    if missing is not None and curve[-1]["time"] - missing >= 2:
        found.setdefault("scale_gap", {"start": missing, "end": curve[-1]["time"], "value": round(curve[-1]["time"] - missing, 2)})
    window = deque(maxlen=200)
    for point in curve:
        t = point["time"]
        if window and (point["break_before"] or t - window[-1]["time"] > 0.8):
            window.clear()
        if (t > curve[-1]["time"] - 1 or point["phase"] != "pouring" or point["pressure"] is None or point["flow"] is None
                or not 2 < point["pressure"] <= 16 or not 0.5 < point["flow"] <= 15):
            window.clear()
            continue
        key = "target_pressure" if point["target_pressure"] is not None else "target_flow"
        if point[key] is None:
            window.clear()
            continue
        if window and (window[-1][key] is None or abs(window[-1][key] - point[key]) > 0.2):
            window.clear()
        window.append(point)
        while t - window[0]["time"] > 2:
            window.popleft()
        if len(window) < 6 or t - window[0]["time"] < 1.5:
            continue
        targets = [p[key] for p in window]
        if max(targets) - min(targets) > 0.3:
            continue
        early = [p for p in window if p["time"] - window[0]["time"] <= 0.6]
        late = [p for p in window if t - p["time"] <= 0.6]
        if min(len(early), len(late)) < 2:
            continue
        drop = median(p["pressure"] for p in early) - median(p["pressure"] for p in late)
        rise = median(p["flow"] for p in late) - median(p["flow"] for p in early)
        if drop >= 1.5 and rise >= 0.9:
            found["resistance_drop"] = {"start": early[-1]["time"], "end": t, "value": round(drop, 2), "rise": round(rise, 2)}
            break
    return [dict(kind=k, **values) for k, values in found.items()] + low_flow_events


def index_revision(db: sqlite3.Connection, revision: int, shot: dict, features: dict) -> None:
    curve, skipped = review_curve(shot)
    recipe = None if skipped else _recipe(shot, features, curve)
    summary = {}
    if recipe:
        resistance = [p["pressure"] / p["flow"] for p in curve if p["phase"] == "pouring"
                      and 2 < (p["pressure"] or 0) <= 16 and 0.5 < (p["flow"] or 0) <= 15]
        temp = features["series"]["group_temperature"]
        segments = {}
        errors = []
        for point, frame in zip(curve, shot["measurements"]):
            target = _finite_number(frame["machine"].get("targetGroupTemperature"))
            actual = point["group_temperature"]
            if target is not None and actual is not None and 50 <= target <= 105 and 0 < actual <= 150:
                errors.append(abs(actual - target))
        rise = next((p["time"] for p in curve if 2 <= (p["pressure"] or 0) <= 16), None)
        if rise is not None:
            segments["pressurization"] = [0, rise]
        target = features["targets"]["target_yield"]
        for phase in ("preinfusion", "pouring"):
            times = [p["time"] for p in curve if p["phase"] == phase]
            if times:
                segments[phase] = [times[0], times[-1]]
        summary = {"duration": features["duration_seconds"], "preinfusion": features["phases"]["preinfusion_seconds"],
                   "pouring": features["phases"]["pouring_seconds"], "temperature": temp["mean"],
                   "temperature_mae": mean(errors) if len(errors) >= 0.8 * len(curve) else None,
                   "pressurization": rise, "target_yield": target["value"] if target["valid"] else None,
                   "temperature_sd": temp["stddev"], "resistance": median(resistance) if len(resistance) >= 5 else None,
                   "segments": segments, "events": _events(curve)}
    db.execute("INSERT OR REPLACE INTO curve_index VALUES (?, ?, ?, ?)", (revision, VERSION, recipe, canonical_json(summary)))


def summary(row: sqlite3.Row) -> dict:
    current = dict(json.loads(row["summary"]), pressure_mae=row["pressure_mae"], flow_mae=row["flow_mae"],
                   actual_yield=row["actual_yield"], yield_delta=None)
    if current["target_yield"] and row["actual_yield"]:
        current["yield_delta"] = row["actual_yield"] - current["target_yield"]
    return current


class _History:
    def __init__(self):
        self.rows = deque()
        self.samples = {key: [] for key in METRICS}

    def append(self, row: dict) -> None:
        if len(self.rows) == WINDOW:
            oldest = self.rows.popleft()
            for key, values in self.samples.items():
                value = oldest[key]
                if value is not None and abs(value) <= 1e6:
                    values.pop(bisect_left(values, value))
        self.rows.append(row)
        for key, values in self.samples.items():
            value = row[key]
            if value is not None and abs(value) <= 1e6:
                insort(values, value)


def _report(current: dict, history: _History) -> dict:
    events = current["events"].copy()
    families = {"scale" if event["kind"].startswith("scale") else "hydraulics" for event in events}
    for key, (floor, family) in METRICS.items():
        value = current[key]
        samples = history.samples[key]
        if value is None or abs(value) > 1e6 or len(samples) < MINIMUM:
            continue
        middle, odd = divmod(len(samples), 2)
        typical = samples[middle] if odd else (samples[middle - 1] + samples[middle]) / 2
        delta = value - typical
        minimum = max(floor, abs(typical) * 0.02 if key != "temperature" else 0)
        if abs(delta / minimum) <= 3.5:
            continue
        mad = median(abs(v - typical) for v in samples)
        score = delta / max(minimum, 1.4826 * mad)
        if abs(score) <= 3.5:
            continue
        region = "pouring" if key == "resistance" else key
        start, end = current["segments"].get(region, (0, current["duration"]))
        event = {"kind": key, "value": round(value, 2), "median": round(typical, 2), "samples": len(samples),
                 "deviation": round(score, 1), "start": start, "end": end}
        if key == "yield_delta":
            event.update(target=current["target_yield"], actual=current["actual_yield"], start=max(0, end - 1))
        events.append(event)
        families.add(family)
    if len(history.rows) < MINIMUM:
        status = "collecting"
    elif len(families) >= 2:
        status = "attention"
    else:
        status = "hint" if events else "typical"
    return {"status": status, "samples": len(history.rows), "events": events}


def analyze(db: sqlite3.Connection, source: str, revision: int | None = None) -> dict:
    query = """SELECT s.source_shot_id, s.shot_timestamp, s.profile_title, s.current_revision_id,
                      s.pressure_mae, s.flow_mae, s.eligible, s.recipe, c.summary, s.actual_yield
               FROM lab_shots s JOIN curve_index c ON c.revision_id=s.current_revision_id
               WHERE s.source_instance=? AND s.soft_deleted_at IS NULL"""
    args = [source]
    if revision is not None:
        query += " AND s.recipe = (SELECT recipe FROM curve_index WHERE revision_id=?)"
        args.append(revision)
    reports = []
    groups = defaultdict(list)
    counts = Counter()
    for row in db.execute(query, args):
        stamp = parse_iso_datetime(row["shot_timestamp"])
        if not row["eligible"] or stamp is None:
            counts["skipped"] += 1
            continue
        groups[row["recipe"], stamp.tzinfo].append((stamp, row))
    for group in groups.values():
        history = _History()
        group.sort(key=lambda entry: (entry[0], entry[1]["source_shot_id"]))
        if revision is not None:
            target = next(((stamp, row) for stamp, row in group if row["current_revision_id"] == revision), None)
            if target is None:
                continue
            end = bisect_left(group, target[0], key=lambda entry: entry[0])
            for _, row in group[max(0, end - WINDOW):end]:
                history.append(summary(row))
            return dict(_report(summary(target[1]), history), version=VERSION, minimum=MINIMUM)
        for _, simultaneous in groupby(group, key=lambda entry: entry[0]):
            batch = []
            for stamp, row in simultaneous:
                current = summary(row)
                batch.append(current)
                report = _report(current, history)
                counts[report["status"]] += 1
                if report["events"]:
                    reports.append(dict(report, source_shot_id=row["source_shot_id"], shot_timestamp=row["shot_timestamp"],
                                        profile=display_name(row["profile_title"])))
            for current in batch:
                history.append(current)
    if revision is not None:
        return {"status": "skipped", "samples": 0, "events": [], "version": VERSION, "minimum": MINIMUM}
    reports.sort(key=lambda item: item["shot_timestamp"], reverse=True)
    reports.sort(key=lambda item: item["status"] != "attention")
    return {"source_instance": source, "version": VERSION, "minimum": MINIMUM, "total": counts.total(),
            "attention": counts["attention"], "skipped": counts["skipped"], "collecting": counts["collecting"], "items": reports}
