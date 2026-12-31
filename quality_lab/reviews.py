from __future__ import annotations

import json
import sqlite3
from datetime import date
from typing import Any

from . import advice, diagnostics, sessions
from .canonical import canonical_json, sha256_hex
from .profiles import display_name
from .rules import evaluate
from .time_utils import utc_now_iso

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS shot_index (
    revision_id INTEGER PRIMARY KEY REFERENCES source_shot_revisions(id),
    context_hash TEXT NOT NULL,
    coffee TEXT, roaster TEXT, batch TEXT, grinder TEXT, setting TEXT,
    duration_seconds REAL, consistency REAL, complete INTEGER NOT NULL,
    pressure_mae REAL, flow_mae REAL
);
CREATE TABLE IF NOT EXISTS review_events (
    source_instance TEXT NOT NULL,
    source_shot_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    base_revision_id INTEGER NOT NULL REFERENCES source_shot_revisions(id),
    review_json TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source_instance, source_shot_id, version),
    FOREIGN KEY (source_instance, source_shot_id)
        REFERENCES source_shots(source_instance, source_shot_id)
);
CREATE TRIGGER IF NOT EXISTS review_events_no_update BEFORE UPDATE ON review_events
BEGIN SELECT RAISE(ABORT, 'review events are immutable'); END;
CREATE TRIGGER IF NOT EXISTS review_events_no_delete BEFORE DELETE ON review_events
BEGIN SELECT RAISE(ABORT, 'review events are immutable'); END;

DROP VIEW IF EXISTS current_reviews;
CREATE VIEW current_reviews AS
SELECT s.*, i.coffee, i.roaster, i.batch,
       CASE WHEN g.id IS NULL THEN i.grinder
            WHEN nullif(trim(json_extract(r.canonical_json, '$.workflow.context.grinderModel')), '') IS NULL
            THEN json_extract(g.details, '$.name') ELSE i.grinder END AS grinder,
       i.setting, i.duration_seconds,
       i.consistency, i.complete, i.pressure_mae, i.flow_mae,
       coalesce(e.version, 0) AS version, e.base_revision_id, e.created_at, e.review_json,
       json_extract(e.review_json, '$.rating') AS rating,
       e.review_json IS NOT NULL AND r.feature_input_hash != b.feature_input_hash AS telemetry_changed,
       e.review_json IS NOT NULL AND i.context_hash != prev.context_hash AS context_changed,
       CASE WHEN e.review_json IS NULL THEN 'pending'
            WHEN r.feature_input_hash != b.feature_input_hash OR i.context_hash != prev.context_hash
            THEN 'stale' ELSE json_extract(e.review_json, '$.state') END AS state
FROM source_shots s
JOIN source_shot_revisions r ON r.id = s.current_revision_id
JOIN shot_index i ON i.revision_id = r.id
LEFT JOIN source_catalog g ON g.source_instance=s.source_instance AND g.kind='grinders' AND g.id=i.grinder
LEFT JOIN review_events e ON e.rowid = (
    SELECT rowid FROM review_events
    WHERE source_instance = s.source_instance AND source_shot_id = s.source_shot_id
    ORDER BY version DESC LIMIT 1
)
LEFT JOIN source_shot_revisions b ON b.id = e.base_revision_id
LEFT JOIN shot_index prev ON prev.revision_id = b.id;
"""

INDEX_FIELDS = ("coffeeName", "coffeeRoaster", "beanBatchId", "grinderModel", "grinderSetting")
CONTEXT_FIELDS = (
    *INDEX_FIELDS,
    "grinderId", "grinderBurrs", "grinderRpm", "finalBeverageType",
)
SENSORY = ("sweetness", "acidity", "bitterness", "body", "balance", "finish")
TAGS = {
    "palate": ("sour", "bitter", "thin", "dry", "sweet", "balanced", "rich"),
    "flavors": ("citrus", "berry", "stone_fruit", "floral", "caramel", "chocolate", "nut", "spice", "fermented", "roasted"),
    "observations": ("spray", "channeling", "uneven", "fast", "slow", "blonding", "stalled"),
    "issues": ("sensor", "timing", "scale", "profile", "interrupted", "other"),
}
MEASUREMENTS = {"dose_g": 1000, "yield_g": 10000, "tds": 100, "ey": 100}
SETUP_FIELDS = ("coffee_batch", "grinder", "grind_setting")
FEEDBACK = {"satisfaction": ("unhappy", "fair", "happy", "excellent"),
            "next_action": ("keep", "finer", "coarser", "later"),
            "preference": ("previous", "same", "current", "unsure")}
ANCHOR = ("previous_shot_id", "previous_revision_id")
LABEL_FIELDS = ("rating", "repeat", *SENSORY, *TAGS, *MEASUREMENTS, "note", *SETUP_FIELDS, "golden", *FEEDBACK, *ANCHOR)


def index_revision(db: sqlite3.Connection, revision_id: int, shot: dict, features: dict) -> None:
    diagnostics.index_revision(db, revision_id, shot, features)
    workflow = shot.get("workflow")
    context = workflow.get("context") if isinstance(workflow, dict) else None
    context = context if isinstance(context, dict) else {}
    metadata = {key: context.get(key) for key in CONTEXT_FIELDS}
    indexed = {key: str(value).strip() for key, value in metadata.items() if type(value) in (str, int, float)}
    if not indexed.get("grinderModel"):
        indexed["grinderModel"] = indexed.get("grinderId")
    indexed["grinderSetting"] = advice.imported_setting(indexed.get("grinderSetting"))
    values = [indexed.get(key) for key in INDEX_FIELDS]
    assessment = evaluate(features)
    adherence = assessment["profile_adherence"]
    db.execute(
        """INSERT OR REPLACE INTO shot_index (
            revision_id, context_hash, coffee, roaster, batch, grinder, setting,
            duration_seconds, consistency, complete, pressure_mae, flow_mae
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (revision_id, sha256_hex(canonical_json(metadata)), *values,
         features["duration_seconds"], assessment["process_consistency"]["subscore"],
         assessment["data_completeness"]["complete"],
         adherence["pressure"]["mae"], adherence["flow"]["mae"]),
    )


ORDER = {
    "newest": "coalesce(shot_timestamp_utc, shot_timestamp) DESC",
    "oldest": "coalesce(shot_timestamp_utc, shot_timestamp) ASC NULLS LAST",
    "rating": "rating DESC", "consistency": "consistency DESC",
    "pressure": "pressure_mae DESC", "flow": "flow_mae DESC",
}


def history(db: sqlite3.Connection, source: str, filters: dict[str, str],
            limit: int, offset: int, include_deleted: bool, *, local_dates: bool = False) -> dict:
    order = ORDER.get(filters.get("sort", "newest"))
    state = filters.get("state")
    if not order or state and state not in ("pending", "accepted", "stale", "excluded"):
        raise ValueError("invalid sort or state")
    where = ["source_instance = ?"]
    args: list[Any] = [source]
    if not include_deleted:
        where.append("soft_deleted_at IS NULL")
    if state:
        where.append("state = ?")
        args.append(state)
    if term := filters.get("q", "").strip():
        db.create_function("display_name", 1, display_name, deterministic=True)
        fields = ("coffee", "roaster", "batch", "lot", "bean_name", "bean_roaster", "mill", "dial", "grinder",
                  "setting", "profile_title", "display_name(profile_title)", "source_shot_id")
        where.append("(" + " OR ".join(f"instr(lower({key}), lower(?))" for key in fields) + ")")
        args.extend([term] * len(fields))
    for key, operator in (("since", ">="), ("until", "<=")):
        if value := filters.get(key):
            day = "local_day(shot_timestamp)" if local_dates else "substr(shot_timestamp, 1, 10)"
            where.append(f"{day} {operator} ?")
            args.append(date.fromisoformat(value).isoformat())
    for key, field, maximum in (("min_rating", "rating", 10), ("min_pressure", "pressure_mae", 1000),
                                ("min_flow", "flow_mae", 1000)):
        if value := filters.get(key):
            number = float(value)
            if not 0 <= number <= maximum:
                raise ValueError(f"invalid {key}")
            where.append(f"{field} >= ?")
            args.append(number)
    if filters.get("quality") not in (None, "incomplete", "golden", "tasting"):
        raise ValueError("invalid quality")
    if filters.get("quality") == "golden":
        where.append("eligible AND golden = 1")
    if filters.get("quality") == "tasting":
        where.append("eligible AND rating IS NULL AND json_extract(review_json, '$.satisfaction') IS NULL")
    if filters.get("quality") == "incomplete":
        where.append("complete = 0")
    clause = " FROM lab_shots WHERE " + " AND ".join(where)
    total, reviewed = db.execute(
        "SELECT count(*), count(*) FILTER (WHERE state IN ('accepted', 'excluded'))" + clause, args
    ).fetchone()
    if focus := filters.get("focus"):
        match = db.execute(
            f"""SELECT position FROM (
                SELECT source_shot_id, row_number() OVER (ORDER BY {order}, source_shot_id) - 1 AS position
                {clause}
            ) WHERE source_shot_id = ?""",
            (*args, focus),
        ).fetchone()
        if match:
            offset = match[0] // limit * limit
    rows = db.execute(
        """SELECT source_shot_id, shot_timestamp, profile_title, soft_deleted_at,
                  coffee, roaster, CASE WHEN state = 'stale' THEN grinder ELSE mill END AS grinder,
                  setting, duration_seconds, consistency, complete,
                  actual_dose_weight, actual_yield, state, rating, pressure_mae, flow_mae, lot, golden, bean_name,
                  json_extract(review_json, '$.satisfaction') AS satisfaction
           FROM lab_shots
           WHERE """ + " AND ".join(where) + f" ORDER BY {order}, source_shot_id LIMIT ? OFFSET ?",
        (*args, limit + 1, offset),
    ).fetchall()
    next_id = rows[limit]["source_shot_id"] if len(rows) > limit else None
    items = [dict(row, profile_display=display_name(row["profile_title"])) for row in rows[:limit]]
    return {"source_instance": source, "total": total, "reviewed": reviewed, "next_id": next_id,
            "limit": limit, "offset": offset, "items": items}


def current(db: sqlite3.Connection, source: str, shot_id: str) -> dict:
    row = db.execute(
        """SELECT version, base_revision_id, created_at, review_json, state,
                  telemetry_changed, context_changed FROM current_reviews
           WHERE source_instance = ? AND source_shot_id = ?""", (source, shot_id),
    ).fetchone()
    if row is None:
        raise KeyError(shot_id)
    return from_row(row)


def from_row(row: sqlite3.Row) -> dict:
    result = {key: row[key] for key in ("version", "base_revision_id", "created_at", "state")}
    result["review"] = json.loads(row["review_json"] or "null")
    for key in ("telemetry_changed", "context_changed"):
        result[key] = bool(row[key])
    return result


def events(db: sqlite3.Connection, source: str, shot_id: str) -> list[dict]:
    rows = db.execute(
        """SELECT version, base_revision_id, created_at, review_json FROM review_events
           WHERE source_instance = ? AND source_shot_id = ? ORDER BY version DESC""", (source, shot_id),
    )
    return [{"version": row[0], "base_revision_id": row[1], "created_at": row[2],
             "review": json.loads(row[3] or "null")} for row in rows]


def validate(review: Any) -> None:
    if not isinstance(review, dict) or review.get("state") not in ("accepted", "excluded", "pending"):
        raise ValueError("invalid review state")
    if review["state"] == "pending" and (len(review) == 1 or review.keys() - {"state", *SETUP_FIELDS}):
        raise ValueError("pending records can only carry setup fields")
    if review.keys() - {"state", *LABEL_FIELDS}:
        raise ValueError("unknown review field")
    for key, choices in FEEDBACK.items():
        if key in review and review[key] not in choices:
            raise ValueError(f"invalid {key}")
    if "preference" in review:
        if (not isinstance(review.get("previous_shot_id"), str) or not review["previous_shot_id"]
                or type(review.get("previous_revision_id")) is not int or review["previous_revision_id"] <= 0):
            raise ValueError("invalid previous shot")
    elif any(key in review for key in ANCHOR):
        raise ValueError("unexpected previous shot")
    for key in SETUP_FIELDS:
        if key in review:
            value = review[key]
            if not isinstance(value, str) or not value.strip() or len(value) > 120 or not value.isprintable():
                raise ValueError(f"invalid {key}")
    for key, maximum in {"rating": 10, **MEASUREMENTS}.items():
        if key in review and (type(review[key]) not in (float, int) or not 0 <= review[key] <= maximum):
            raise ValueError(f"invalid {key}")
    for key in SENSORY:
        if key in review and (type(review[key]) is not int or not 1 <= review[key] <= 5):
            raise ValueError(f"invalid {key}")
    for key in ("repeat", "golden"):
        if key in review and type(review[key]) is not bool:
            raise ValueError(f"invalid {key}")
    if review.get("golden") and (review["state"] != "accepted" or review.get("issues")):
        raise ValueError("golden shots require an accepted review without issues")
    for key, choices in TAGS.items():
        values = review.get(key, [])
        if (not isinstance(values, list) or any(tag not in choices for tag in values)
                or len(values) != len(set(values))):
            raise ValueError(f"invalid {key}")
    note = review.get("note", "")
    if not isinstance(note, str) or len(note) > 4000 or "\x00" in note:
        raise ValueError("invalid note")


class ReviewConflict(Exception):
    pass


def save(db: sqlite3.Connection, source: str, shot_id: str, payload: Any) -> dict:
    required = {"source_instance", "expected_version", "base_revision_id", "review"}
    if not isinstance(payload, dict) or payload.keys() - {"setup_token"} != required:
        raise ValueError("invalid review request")
    if "setup_token" in payload and not isinstance(payload["setup_token"], str):
        raise ValueError("invalid session setup")
    if payload["source_instance"] != source:
        raise ValueError("incorrect source instance")
    for key in ("expected_version", "base_revision_id"):
        if type(payload[key]) is not int or payload[key] < 0:
            raise ValueError(f"invalid {key}")
    review = payload["review"]
    if review is not None:
        validate(review)
        if review["state"] == "pending":
            raise ValueError("pending setup is reserved for batch operations")
    db.execute("PRAGMA busy_timeout = 1000")
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT version, current_revision_id, review_json FROM current_reviews
               WHERE source_instance = ? AND source_shot_id = ? AND soft_deleted_at IS NULL""",
            (source, shot_id),
        ).fetchone()
        if row is None:
            raise KeyError(shot_id)
        version, revision, saved = row
        if version != payload["expected_version"] or revision != payload["base_revision_id"]:
            raise ReviewConflict
        previous = json.loads(saved or "{}")
        compare = review and "preference" in review and any(
            review[k] != previous.get(k) for k in ("preference", *ANCHOR))
        if compare and (review["state"] != "accepted" or review.get("issues")):
            raise ValueError("a new preference requires an accepted review without issues")
        if compare or "setup_token" in payload:
            session = sessions.detail(db, source, shot_id, previous)
            if "setup_token" in payload and session.get("setup_token") != payload["setup_token"]:
                raise ReviewConflict
            if compare and not sessions.matches(session["previous"], review):
                raise ReviewConflict
        append_event(db, source, shot_id, version + 1, revision, review)
        if review and review.get("golden"):
            eligible = db.execute("""SELECT 1 FROM lab_shots WHERE source_instance=? AND source_shot_id=?
                                     AND eligible AND lot IS NOT NULL""", (source, shot_id)).fetchone()
            if not eligible:
                raise ValueError("golden shots require an eligible shot with a batch")
        return current(db, source, shot_id)


def append_event(db: sqlite3.Connection, source: str, shot_id: str, version: int, revision: int,
                 review: dict | None) -> None:
    db.execute(
        """INSERT INTO review_events
           (source_instance, source_shot_id, version, base_revision_id, review_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (source, shot_id, version, revision, canonical_json(review) if review is not None else None, utc_now_iso()),
    )
