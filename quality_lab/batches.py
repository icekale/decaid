from __future__ import annotations

import json
import sqlite3

from . import reviews
from .canonical import canonical_json, sha256_hex
from .time_utils import utc_now_iso

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS annotation_batches (
    source_instance TEXT NOT NULL, token TEXT NOT NULL, changes TEXT NOT NULL,
    applied TEXT NOT NULL, created_at TEXT NOT NULL, undone_at TEXT,
    PRIMARY KEY(source_instance, token)
);
"""


def _receipt(row: sqlite3.Row) -> dict:
    items = json.loads(row["applied"])
    return {"token": row["token"], "changes": json.loads(row["changes"]), "count": len(items),
            "ids": [item["source_shot_id"] for item in items], "created_at": row["created_at"],
            "undone": row["undone_at"] is not None, "undone_at": row["undone_at"]}


def history(db: sqlite3.Connection, source: str) -> dict:
    rows = db.execute("SELECT * FROM annotation_batches WHERE source_instance=? ORDER BY created_at DESC", (source,))
    return {"source_instance": source, "items": [_receipt(row) for row in rows]}


def check_identity(item: dict) -> None:
    if (not isinstance(item, dict) or item.keys() != {"source_shot_id", "current_revision_id", "version"}
            or not isinstance(item["source_shot_id"], str) or not item["source_shot_id"]
            or type(item["version"]) is not int or item["version"] < 0
            or type(item["current_revision_id"]) is not int or item["current_revision_id"] <= 0):
        raise ValueError("invalid shot identity")


def _current(db: sqlite3.Connection, source: str, item: dict) -> sqlite3.Row:
    row = db.execute("""SELECT current_revision_id, version, state, review_json, lot, mill, dial
                        FROM lab_shots WHERE source_instance=? AND source_shot_id=? AND soft_deleted_at IS NULL""",
                     (source, item["source_shot_id"])).fetchone()
    if not row or row["version"] != item["version"] or row["current_revision_id"] != item["current_revision_id"]:
        raise reviews.ReviewConflict
    return row


def _blocked(row: sqlite3.Row, changes: dict) -> str | None:
    if row["state"] not in ("pending", "accepted"):
        return row["state"]
    if "state" in changes and row["state"] != "pending":
        return "reviewed"
    for key, column in (("coffee_batch", "lot"), ("grinder", "mill"), ("grind_setting", "dial")):
        if key in changes and row[column]:
            return "filled"
    return None


def _batch(db: sqlite3.Connection, source: str, payload: dict, apply: bool) -> dict:
    required = {"source_instance", "shots", "changes"}
    if apply:
        required.add("token")
    if not isinstance(payload, dict) or payload.keys() != required or payload["source_instance"] != source:
        raise ValueError("invalid batch")
    shots, changes = payload["shots"], payload["changes"]
    if not isinstance(shots, list) or not 1 <= len(shots) <= 200:
        raise ValueError("select 1 to 200 shots")
    if not isinstance(changes, dict) or not changes:
        raise ValueError("missing changes")
    if changes != {"state": "excluded"}:
        if changes.keys() - set(reviews.SETUP_FIELDS):
            raise ValueError("invalid setup")
        reviews.validate({"state": "pending", **changes})
    for item in shots:
        check_identity(item)
    if len({item["source_shot_id"] for item in shots}) != len(shots):
        raise ValueError("duplicate shot")
    token = sha256_hex(canonical_json([source, changes, shots]))
    if apply:
        if payload["token"] != token:
            raise reviews.ReviewConflict
        prior = db.execute("SELECT * FROM annotation_batches WHERE source_instance=? AND token=?", (source, token)).fetchone()
        if prior:
            return _receipt(prior)
    applied, skipped = [], []
    for item in shots:
        row = _current(db, source, item)
        reason = _blocked(row, changes)
        if reason:
            skipped.append({"source_shot_id": item["source_shot_id"], "reason": reason})
            continue
        next_item = dict(item, version=row["version"] + 1)
        applied.append(next_item)
        if apply:
            review = json.loads(row["review_json"] or '{}')
            updated = {"state": row["state"], **review, **changes}
            reviews.validate(updated)
            reviews.append_event(db, source, item["source_shot_id"], next_item["version"], row["current_revision_id"], updated)
    if not apply:
        return {"token": token, "count": len(applied), "ids": [item["source_shot_id"] for item in applied], "skipped": skipped}
    if not applied:
        raise ValueError("no eligible changes")
    row = db.execute("""INSERT INTO annotation_batches(source_instance,token,changes,applied,created_at)
                        VALUES(?,?,?,?,?) RETURNING *""", (source, token, canonical_json(changes), canonical_json(applied),
                                                            utc_now_iso())).fetchone()
    return _receipt(row)


def preview(db: sqlite3.Connection, source: str, payload: dict) -> dict:
    return _batch(db, source, payload, False)


def apply(db: sqlite3.Connection, source: str, payload: dict) -> dict:
    return _batch(db, source, payload, True)


def undo(db: sqlite3.Connection, source: str, payload: dict) -> dict:
    if (not isinstance(payload, dict) or payload.keys() != {"source_instance", "token"}
            or payload["source_instance"] != source or not isinstance(payload["token"], str)):
        raise ValueError("invalid undo")
    key = (source, payload["token"])
    batch = db.execute("SELECT * FROM annotation_batches WHERE source_instance=? AND token=?", key).fetchone()
    if not batch:
        raise reviews.ReviewConflict
    if batch["undone_at"]:
        return _receipt(batch)
    for item in json.loads(batch["applied"]):
        row = _current(db, source, item)
        shot_id = item["source_shot_id"]
        before = db.execute("""SELECT review_json FROM review_events
                               WHERE source_instance=? AND source_shot_id=? AND version=?""",
                            (source, shot_id, row["version"] - 1)).fetchone()
        review = json.loads(before[0]) if before and before[0] else None
        reviews.append_event(db, source, shot_id, row["version"] + 1, row["current_revision_id"], review)
    row = db.execute("""UPDATE annotation_batches SET undone_at=? WHERE source_instance=? AND token=? RETURNING *""",
                     (utc_now_iso(), *key)).fetchone()
    return _receipt(row)
