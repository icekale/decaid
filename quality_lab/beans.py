from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from datetime import date
from statistics import median

from . import grinders
from .canonical import canonical_json
from .profiles import display_name
from .reviews import ReviewConflict
from .time_utils import parse_iso_datetime, utc_now_iso

SCHEMA_SQL = grinders.SCHEMA_SQL + """
CREATE TABLE IF NOT EXISTS bean_batches (
    source_instance TEXT NOT NULL, batch TEXT NOT NULL, details TEXT NOT NULL,
    PRIMARY KEY (source_instance, batch)
);
CREATE TABLE IF NOT EXISTS bean_selection (
    source_instance TEXT PRIMARY KEY, version INTEGER NOT NULL, active TEXT, since TEXT NOT NULL,
    FOREIGN KEY (source_instance, active) REFERENCES bean_batches(source_instance, batch)
);
CREATE TABLE IF NOT EXISTS bean_links (
    source_instance TEXT NOT NULL, source_shot_id TEXT NOT NULL, batch TEXT NOT NULL,
    grinder TEXT, setting TEXT,
    PRIMARY KEY (source_instance, source_shot_id),
    FOREIGN KEY (source_instance, source_shot_id) REFERENCES source_shots(source_instance, source_shot_id),
    FOREIGN KEY (source_instance, batch) REFERENCES bean_batches(source_instance, batch)
);
DROP VIEW IF EXISTS lab_shots;
CREATE VIEW lab_shots AS
WITH effective AS (
SELECT s.*, c.recipe, o.actual_yield, o.actual_dose_weight,
       c.recipe IS NOT NULL AND s.complete = 1 AND s.state IN ('accepted','pending')
         AND s.soft_deleted_at IS NULL AND o.yield_status != 'invalid'
         AND (o.actual_yield IS NULL OR o.actual_yield > 0)
         AND coalesce(json_array_length(s.review_json, '$.issues'),0) = 0 AS eligible,
       coalesce(trim(json_extract(s.review_json, '$.coffee_batch')), nullif(trim(s.batch),''),
                CASE WHEN nullif(trim(s.coffee),'') IS NULL THEN l.batch END) AS lot,
       l.batch AS linked_batch,
       coalesce(json_extract(s.review_json, '$.grinder'), nullif(s.grinder,''), l.grinder) AS recorded_mill,
       g.name AS default_grinder,
       coalesce(json_extract(s.review_json, '$.grind_setting'), s.setting,
                CASE WHEN coalesce(json_extract(s.review_json, '$.grinder'),nullif(s.grinder,''),l.grinder)
                          IS l.grinder THEN l.setting END) AS dial,
       json_extract(s.review_json, '$.golden') AS golden
FROM current_reviews s JOIN curve_index c ON c.revision_id=s.current_revision_id
JOIN outcome_labels o ON o.revision_id=s.current_revision_id
LEFT JOIN grinder_links g ON g.source_instance=s.source_instance AND g.source_shot_id=s.source_shot_id
LEFT JOIN bean_links l ON l.source_instance=s.source_instance AND l.source_shot_id=s.source_shot_id
    AND nullif(trim(s.batch),'') IS NULL AND nullif(trim(s.coffee),'') IS NULL
    AND coalesce(trim(json_extract(s.review_json, '$.coffee_batch')), l.batch)=l.batch
)
SELECT e.*, coalesce(e.recorded_mill, e.default_grinder) AS mill,
       coalesce(json_extract(b.details, '$.name'), CASE WHEN e.batch=e.lot THEN nullif(e.coffee,'') END,
                json_extract(bean.details, '$.name')) AS bean_name,
       coalesce(json_extract(b.details, '$.roaster'), CASE WHEN e.batch=e.lot THEN nullif(e.roaster,'') END,
                json_extract(bean.details, '$.roaster')) AS bean_roaster,
       coalesce(json_extract(b.details, '$.roast_date'), json_extract(lot.details, '$.roast_date')) AS roast_date
FROM effective e LEFT JOIN bean_batches b ON e.source_instance=b.source_instance AND e.lot=b.batch
LEFT JOIN source_catalog lot ON lot.source_instance=e.source_instance AND lot.kind='bean-batches' AND lot.id=e.lot
LEFT JOIN source_catalog bean ON bean.source_instance=e.source_instance AND bean.kind='beans'
    AND bean.id=json_extract(lot.details, '$.bean_id');
"""
FIELDS = {"batch", "name", "roaster", "process", "level", "roast_date", "grinder", "grind_setting", "dose"}


def _validate(record: dict) -> None:
    if not isinstance(record, dict) or set(record) - FIELDS or not {"name", "batch"} <= record.keys():
        raise ValueError("invalid bean fields")
    for key, value in record.items():
        if key == "dose":
            if type(value) not in (float, int) or not 0 < value <= 1000:
                raise ValueError("invalid dose")
        elif (not isinstance(value, str) or not value or len(value) > 120 or not value.isprintable()
              or value != value.strip()):
            raise ValueError("invalid bean value")
    if "roast_date" in record and date.fromisoformat(record["roast_date"]).isoformat() != record["roast_date"]:
        raise ValueError("invalid roast date")


def save(db: sqlite3.Connection, source: str, payload: dict) -> dict:
    required = {"source_instance", "expected_version", "active"}
    if not isinstance(payload, dict) or payload.keys() not in (required, required | {"batch"}):
        raise ValueError("invalid batch request")
    version, active = payload["expected_version"], payload["active"]
    if payload["source_instance"] != source or type(version) is not int or version < 0:
        raise ValueError("invalid source or version")
    if active is not None and not isinstance(active, str):
        raise ValueError("invalid selection")
    if "batch" in payload:
        _validate(payload["batch"])
    db.execute("PRAGMA busy_timeout=1000")
    with db:
        db.execute("BEGIN IMMEDIATE")
        before = db.execute("SELECT * FROM bean_selection WHERE source_instance=?", (source,)).fetchone()
        if version != (before["version"] if before else 0):
            raise ReviewConflict
        if "batch" in payload:
            batch = payload["batch"]
            db.execute("""INSERT INTO bean_batches VALUES (?, ?, ?) ON CONFLICT(source_instance,batch)
                          DO UPDATE SET details=excluded.details""", (source, batch["batch"], canonical_json(batch)))
        if active is not None and not db.execute("SELECT 1 FROM bean_batches WHERE source_instance=? AND batch=?",
                                                 (source, active)).fetchone():
            raise ValueError("unknown batch")
        since = before["since"] if before and before["active"] == active else utc_now_iso()
        db.execute("INSERT OR REPLACE INTO bean_selection VALUES (?, ?, ?, ?)", (source, version + 1, active, since))
        return book(db, source)


def link_new(db: sqlite3.Connection, source: str, key: str) -> None:
    row = db.execute("""SELECT s.shot_timestamp, local_day(s.shot_timestamp) AS day, b.details, a.since, s.grinder FROM lab_shots s
                        JOIN bean_selection a USING (source_instance)
                        JOIN bean_batches b ON b.source_instance=a.source_instance AND b.batch=a.active
                        WHERE s.source_instance=? AND s.source_shot_id=? AND s.eligible AND s.lot IS NULL
                        AND nullif(trim(s.coffee),'') IS NULL""", (source, key)).fetchone()
    if not row:
        return
    stamp = parse_iso_datetime(row["shot_timestamp"])
    if stamp is None or stamp.tzinfo is None or stamp < parse_iso_datetime(row["since"]):
        return
    bean = json.loads(row["details"])
    if not row["day"] or bean.get("roast_date", "") > row["day"]:
        return
    grinder = bean.get("grinder")
    dial = bean.get("grind_setting") if not row["grinder"] or row["grinder"] == grinder else None
    db.execute("INSERT INTO bean_links VALUES (?, ?, ?, ?, ?)", (source, key, bean["batch"], grinder, dial))


def _age(day: str | None, roast_date: str | None) -> int | None:
    if day and roast_date:
        try:
            days = (date.fromisoformat(day) - date.fromisoformat(roast_date)).days
        except ValueError:
            return None
        if days >= 0:
            return days
    return None


def detail(db: sqlite3.Connection, source: str, key: str) -> dict:
    row = db.execute("""SELECT *, local_day(shot_timestamp) AS day FROM lab_shots
                        WHERE source_instance=? AND source_shot_id=?""", (source, key)).fetchone()
    origin = None
    if json.loads(row["review_json"] or "{}").get("coffee_batch"):
        origin = "manual"
    elif row["lot"]:
        origin = "automatic" if row["linked_batch"] else "source"
    return {"batch": row["lot"], "origin": origin, "name": row["bean_name"], "roaster": row["bean_roaster"],
            "age": _age(row["day"], row["roast_date"]), "linked_batch": row["linked_batch"],
            "grinder": row["mill"], "grinder_default": row["recorded_mill"] is None and row["default_grinder"] is not None,
            "grind_setting": row["dial"], "previous_grind_settings": grinders.previous_settings(db, row),
            "eligible": bool(row["eligible"])}


def _summary(items: list) -> dict:
    result = {"count": len(items)}
    for key in ("rating", "duration_seconds"):
        values = [row[key] for row in items if row[key] is not None]
        if len(values) >= 5:
            result[key] = round(median(values), 2)
    dialed = [row for row in items if row["grind_setting"]]
    if len(dialed) >= 5 and len({row["grinder"] for row in dialed}) == 1:
        result["common_setting"] = Counter(row["grind_setting"] for row in dialed).most_common(1)[0][0]
    return result


def book(db: sqlite3.Connection, source: str) -> dict:
    selection = db.execute("SELECT * FROM bean_selection WHERE source_instance=?", (source,)).fetchone()
    records = {row["batch"]: json.loads(row["details"]) for row in db.execute(
        "SELECT * FROM bean_batches WHERE source_instance=? ORDER BY batch", (source,))}
    unbatched = []
    for bean, batch, details in db.execute("""
            SELECT b.details, lot.id, lot.details FROM source_catalog b
            LEFT JOIN source_catalog lot ON lot.source_instance=b.source_instance AND lot.kind='bean-batches'
                AND json_extract(lot.details, '$.bean_id')=b.id
            WHERE b.source_instance=? AND b.kind='beans' ORDER BY b.id, lot.id""", (source,)):
        if batch is None:
            unbatched.append(json.loads(bean))
        elif batch not in records:
            fields = json.loads(details)
            del fields["bean_id"]
            records[batch] = dict(json.loads(bean), **fields, batch=batch, decaid=True)
    groups = defaultdict(list)
    for row in db.execute("""SELECT lot,coffee,roaster,source_shot_id,shot_timestamp,profile_title,duration_seconds,
                                    rating,mill,dial,actual_dose_weight,actual_yield,review_json,golden,recipe,
                                    local_day(shot_timestamp) AS day
                             FROM lab_shots WHERE source_instance=? AND eligible AND lot IS NOT NULL
                             ORDER BY coalesce(shot_timestamp_utc,shot_timestamp) DESC,source_shot_id""", (source,)):
        lot = row["lot"]
        record = records.setdefault(lot, {"batch": lot, "name": row["coffee"] or lot, "roaster": row["roaster"]})
        review = json.loads(row["review_json"] or "{}")
        groups[lot].append({"source_shot_id": row["source_shot_id"], "shot_timestamp": row["shot_timestamp"],
                            "age": _age(row["day"], record.get("roast_date")), "duration_seconds": row["duration_seconds"],
                            "profile": display_name(row["profile_title"]), "recipe": row["recipe"],
                            "rating": row["rating"], "grinder": row["mill"],
                            "grind_setting": row["dial"], "golden": bool(row["golden"]),
                            "dose": review.get("dose_g", row["actual_dose_weight"]),
                            "yield_g": review.get("yield_g", row["actual_yield"])})
    known = {record["name"] for record in records.values()}
    known.update(bean["name"] for bean in unbatched)
    for (name,) in db.execute("""SELECT id FROM source_catalog WHERE source_instance=?
                                AND kind='dial-beans' ORDER BY id""", (source,)):
        if name not in known:
            unbatched.append({"name": name, "dial": True})
    batches = []
    for lot, record in records.items():
        items = groups[lot]
        rated = [item for item in items if item["rating"] is not None]
        buckets = defaultdict(list)
        recipes = defaultdict(list)
        for item in items:
            recipes[item.pop("recipe")].append(item)
            age = item["age"]
            if age is not None:
                bucket = max(0, min(3, (age - 1) // 7))
                buckets[bucket].append(item)
        ages = [dict(label=("0–7", "8–14", "15–21", "22+")[i], **_summary(buckets[i])) for i in sorted(buckets)]
        profiles = [dict(label=group[0]["profile"], **_summary(group)) for group in recipes.values()]
        batches.append(dict(record, **_summary(items), items=items, ages=ages, profiles=profiles, rated=len(rated),
                            best=max(rated, key=lambda item: item["rating"], default=None)))
    return {"source_instance": source, "version": selection["version"] if selection else 0,
            "active": selection["active"] if selection else None, "batches": batches, "unbatched": unbatched}


def tastings(db: sqlite3.Connection, source: str) -> dict:
    rows = db.execute("""SELECT source_shot_id,shot_timestamp,profile_title,coffee,lot,first_seen_at,current_revision_id,
                                duration_seconds,actual_dose_weight,actual_yield,version,
                                json_extract(review_json, '$.dose_g') AS manual_dose_g,
                                json_extract(review_json, '$.yield_g') AS manual_yield_g FROM lab_shots
                         WHERE source_instance=? AND eligible AND rating IS NULL
                           AND json_extract(review_json, '$.satisfaction') IS NULL
                         ORDER BY coalesce(shot_timestamp_utc,shot_timestamp) DESC,source_shot_id""", (source,))
    items = [dict(row, profile_display=display_name(row["profile_title"])) for row in rows]
    return {"source_instance": source, "items": items}
