from __future__ import annotations

import json
import re
import sqlite3

from . import advice, batches, overview, reviews
from .canonical import canonical_json, sha256_hex
from .features import EXTRACTOR_VERSION
from .time_utils import parse_iso_datetime, utc_now_iso

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS experiments (
    source_instance TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
    request_hash TEXT NOT NULL, snapshot TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(source_instance, id, version)
);
CREATE TRIGGER IF NOT EXISTS experiments_no_update BEFORE UPDATE ON experiments
BEGIN SELECT RAISE(ABORT, 'experiment events are immutable'); END;
CREATE TRIGGER IF NOT EXISTS experiments_no_delete BEFORE DELETE ON experiments
BEGIN SELECT RAISE(ABORT, 'experiment events are immutable'); END;
"""
OPEN = ("waiting", "paired")


def _latest(db: sqlite3.Connection, source: str) -> list[dict]:
    rows = db.execute("""SELECT snapshot FROM experiments e WHERE source_instance=? AND version=(
                         SELECT max(version) FROM experiments WHERE source_instance=e.source_instance AND id=e.id)
                         ORDER BY created_at DESC""", (source,))
    return [json.loads(row[0]) for row in rows]


def _shot(db: sqlite3.Connection, source: str, key: str) -> dict:
    row = db.execute(overview.MEASUREMENTS + " AND s.source_shot_id=?", (EXTRACTOR_VERSION, source, key)).fetchone()
    if not row or not row["eligible"]:
        raise reviews.ReviewConflict
    shot = overview.measurement(row)
    workflow = db.execute("""SELECT json_extract(canonical_json, '$.workflow') FROM source_shot_revisions
                             WHERE id=?""", (row["current_revision_id"],)).fetchone()[0]
    review = json.loads(row["review_json"] or '{}')
    if row["dial"] and not row["setting"] and not review.get("grind_setting"):
        shot["inferred_grind"] = True
    linked = advice.with_linked_batch(review, row["linked_batch"], row["mill"], row["dial"])
    setup, fixed = advice._setup(json.loads(workflow), linked, row["actual_yield"], row["actual_dose_weight"])
    if shot["dose_g"] is not None and shot["dose_source"] == "target":
        fixed["dose_source"] = "annotation"
    shot.update(grind=shot["setting"], dose=setup["dose"], dose_basis=setup["dose_source"],
                group_temperature=shot.pop("temperature"), temperature=setup["temperature"])
    if not fixed["shape"]:
        fixed["shape"] = json.loads(workflow)["profile"]["steps"]
    shot["controls"] = sha256_hex(canonical_json(fixed))
    return shot


def _equal(key: str, left, right) -> bool:
    if key == "grind" and left and right:
        return advice._dial(left) == advice._dial(right)
    return left == right


def _warnings(trial: dict, shot: dict) -> list[str]:
    before = trial["before"]
    warnings = []
    if before.get("inferred_grind") or shot.get("inferred_grind"):
        warnings.append("inferred_grind")
    for key in ("batch", "grinder", "target_yield", *advice.PARAMETERS):
        expected = trial["target"] if key == trial["parameter"] else before[key]
        if expected in (None, "") or shot[key] in (None, ""):
            warnings.append("missing_" + key)
        elif not _equal(key, expected, shot[key]):
            warnings.append(key)
    if trial["parameter"] != "dose" and before["target_dose"] != shot["target_dose"] and "dose" not in warnings:
        warnings.append("dose")
    if before["controls"] != shot["controls"]:
        warnings.append("controls")
    return warnings


def _candidates(db: sqlite3.Connection, source: str, trial: dict) -> tuple[list[dict], int]:
    rows = db.execute("""SELECT s.source_shot_id, s.shot_timestamp_utc FROM lab_shots s
                         WHERE s.source_instance=? AND s.eligible AND s.current_revision_id>?
                           AND s.shot_timestamp_utc>?
                           AND NOT EXISTS(SELECT 1 FROM source_shot_revisions r WHERE r.source_instance=s.source_instance
                               AND r.source_shot_id=s.source_shot_id AND r.id<=?)
                         ORDER BY s.shot_timestamp_utc, s.source_shot_id""",
                      (source, trial["watermark"], trial["baseline_utc"], trial["watermark"]))
    candidates = []
    before_start = 0
    for row in rows:
        if row["shot_timestamp_utc"] < trial["started_at"]:
            before_start += 1
            continue
        if row["source_shot_id"] in trial["skipped"]:
            continue
        shot = _shot(db, source, row["source_shot_id"])
        warnings = _warnings(trial, shot)
        if candidates:
            warnings.append("intervening")
        shot.update(warnings=warnings, matched=not warnings)
        shot["token"] = sha256_hex(canonical_json([source, trial["id"], trial["version"], shot]))
        candidates.append(shot)
        if len(candidates) == 10:
            break
    return candidates, before_start


def _view(db: sqlite3.Connection, source: str, trial: dict) -> dict:
    result = dict(trial, changed=[], deleted=[], candidates=[], baseline_blocked=False, before_start_count=0)
    for role in ("before", "after"):
        shot = trial.get(role)
        if not shot:
            continue
        row = db.execute("""SELECT current_revision_id, version, soft_deleted_at, eligible FROM lab_shots
                            WHERE source_instance=? AND source_shot_id=?""", (source, shot["source_shot_id"])).fetchone()
        if not row or row["soft_deleted_at"]:
            result["deleted"].append(role)
        elif any(row[key] != shot[key] for key in ("current_revision_id", "version")):
            result["changed"].append(role)
        if trial["status"] == "waiting":
            if not row or not row["eligible"] or row["current_revision_id"] != shot["current_revision_id"]:
                result["baseline_blocked"] = True
            elif row["version"] != shot["version"]:
                current = _shot(db, source, shot["source_shot_id"])
                settings = ("controls", "batch", "grinder", "grind", "inferred_grind", "dose", "dose_basis", "yield_g")
                result["baseline_blocked"] = any(current.get(key) != shot.get(key) for key in settings)
    if trial["status"] == "waiting" and not result["baseline_blocked"]:
        result["candidates"], result["before_start_count"] = _candidates(db, source, trial)
    return result


def history(db: sqlite3.Connection, source: str) -> dict:
    return {"source_instance": source, "items": [_view(db, source, trial) for trial in _latest(db, source)]}


def _validate_target(parameter: str, target) -> None:
    if parameter not in advice.PARAMETERS:
        raise ValueError("invalid parameter")
    if parameter == "grind":
        reviews.validate({"state": "pending", "grind_setting": target})
        if target != target.strip():
            raise ValueError("invalid dial")
    elif type(target) not in (int, float) or not 0 < target <= (100 if parameter == "dose" else 110):
        raise ValueError("invalid target")


def _start(db: sqlite3.Connection, source: str, payload: dict) -> dict:
    if payload.keys() - {"suggestion"} != {"action", "id", "source_instance", "before", "target", "parameter"}:
        raise ValueError("invalid experiment request")
    if any(t["status"] in OPEN for t in _latest(db, source)):
        raise reviews.ReviewConflict
    identity = payload["before"]
    batches.check_identity(identity)
    before = _shot(db, source, identity["source_shot_id"])
    if not identity.items() <= before.items():
        raise reviews.ReviewConflict
    stamp = parse_iso_datetime(before["shot_timestamp"])
    parameter, target = payload["parameter"], payload["target"]
    _validate_target(parameter, target)
    if not stamp or not stamp.tzinfo or before[parameter] in (None, ""):
        raise ValueError("missing baseline")
    if _equal(parameter, before[parameter], target):
        raise ValueError("unchanged parameter")
    watermark = db.execute("SELECT coalesce(max(id),0) FROM source_shot_revisions WHERE source_instance=?", (source,)).fetchone()[0]
    trial = {"id": payload["id"], "version": 1, "status": "waiting", "started_at": utc_now_iso(), "before": before,
             "baseline_utc": utc_now_iso(stamp), "watermark": watermark, "skipped": [], "target": target, "parameter": parameter}
    if "suggestion" in payload:
        suggestion = payload["suggestion"]
        if not isinstance(suggestion, dict) or suggestion.keys() != {"parameter", "target"}:
            raise ValueError("invalid suggestion")
        _validate_target(suggestion["parameter"], suggestion["target"])
        followed = parameter == suggestion["parameter"] and _equal(parameter, suggestion["target"], target)
        trial.update(suggestion=suggestion, followed_suggestion=followed)
    return trial


def _advance(db: sqlite3.Connection, source: str, trial: dict, payload: dict) -> dict:
    action = payload["action"]
    keys = payload.keys() - {"source_instance", "id", "version", "action"}
    if trial["status"] not in OPEN:
        raise reviews.ReviewConflict
    if action == "cancel" and not keys:
        trial.update(status="cancelled")
    elif action == "feedback" and trial["status"] == "paired":
        if keys not in ({"result"}, {"result", "note"}) or payload["result"] not in ("better", "slightly", "same", "worse"):
            raise ValueError("invalid feedback")
        note = payload.get("note", "")
        if not isinstance(note, str) or len(note) > 1000 or chr(0) in note:
            raise ValueError("invalid note")
        trial.update(status="complete", result=payload["result"], note=note)
    elif action in ("pair", "skip") and trial["status"] == "waiting":
        if keys not in ({"token"}, {"token", "acknowledge"}):
            raise ValueError("invalid candidate")
        candidates = _view(db, source, trial)["candidates"]
        candidate = next((row for row in candidates if row["token"] == payload["token"]), None)
        if not candidate or "intervening" in candidate["warnings"]:
            raise reviews.ReviewConflict
        if action == "skip":
            trial["skipped"].append(candidate["source_shot_id"])
        else:
            if candidate["warnings"] and payload.get("acknowledge") is not True:
                raise reviews.ReviewConflict
            trial.update(status="paired", after=candidate)
    else:
        raise ValueError("invalid transition")
    trial["version"] += 1
    return trial


def save(db: sqlite3.Connection, source: str, payload: dict) -> dict:
    if (not isinstance(payload, dict) or payload.get("source_instance") != source
            or not isinstance(payload.get("id"), str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", payload["id"])
            or not isinstance(payload.get("action"), str)):
        raise ValueError("invalid experiment")
    key = (source, payload["id"])
    prior = db.execute("SELECT * FROM experiments WHERE source_instance=? AND id=? ORDER BY version DESC LIMIT 1", key).fetchone()
    signature = sha256_hex(canonical_json(payload))
    if prior and prior["request_hash"] == signature:
        return _view(db, source, json.loads(prior["snapshot"]))
    if payload["action"] == "start":
        if prior:
            raise reviews.ReviewConflict
        trial = _start(db, source, payload)
    else:
        if not prior or type(payload.get("version")) is not int or prior["version"] != payload["version"]:
            raise reviews.ReviewConflict
        trial = _advance(db, source, json.loads(prior["snapshot"]), payload)
    db.execute("INSERT INTO experiments VALUES (?,?,?,?,?,?)",
               (*key, trial["version"], signature, canonical_json(trial), utc_now_iso()))
    return _view(db, source, trial)
