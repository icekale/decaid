from __future__ import annotations

import sqlite3

from .canonical import canonical_json, sha256_hex
from .profiles import is_maintenance
from .reviews import ReviewConflict
from .time_utils import utc_now_iso

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS grinder_profiles (
    source_instance TEXT NOT NULL, name TEXT NOT NULL,
    PRIMARY KEY (source_instance, name)
);
CREATE TABLE IF NOT EXISTS grinder_defaults (
    source_instance TEXT NOT NULL, since TEXT NOT NULL, name TEXT,
    PRIMARY KEY (source_instance, since)
);
CREATE TABLE IF NOT EXISTS grinder_links (
    source_instance TEXT NOT NULL, source_shot_id TEXT NOT NULL, name TEXT NOT NULL,
    PRIMARY KEY (source_instance, source_shot_id),
    FOREIGN KEY (source_instance, source_shot_id) REFERENCES source_shots(source_instance, source_shot_id)
);
"""


def _valid_name(name: object) -> bool:
    return isinstance(name, str) and 0 < len(name) <= 120 and name.isprintable() and name == name.strip()


def _default_at(db: sqlite3.Connection, source: str, stamp: str) -> str | None:
    row = db.execute("""SELECT name FROM grinder_defaults WHERE source_instance=? AND since<=?
                        ORDER BY since DESC LIMIT 1""", (source, stamp)).fetchone()
    return row[0] if row else None


def link_new(db: sqlite3.Connection, source: str, key: str, stamp: str | None, title: str | None) -> None:
    if not stamp or not title or not title.strip() or is_maintenance(title):
        return
    name = _default_at(db, source, stamp)
    if name:
        db.execute("INSERT INTO grinder_links VALUES (?, ?, ?)", (source, key, name))


def previous_settings(db: sqlite3.Connection, shot: sqlite3.Row) -> dict[str, str]:
    if not shot["eligible"] or shot["dial"] or not shot["shot_timestamp_utc"]:
        return {}
    rows = db.execute("""
        WITH recorded AS (
            SELECT trim(mill) AS name, trim(dial) AS value,
                   rank() OVER (PARTITION BY trim(mill) ORDER BY shot_timestamp_utc DESC) AS recency
            FROM lab_shots
            WHERE source_instance = ? AND soft_deleted_at IS NULL AND shot_timestamp_utc < ?
              AND eligible AND mill IS NOT NULL AND dial IS NOT NULL
              AND (json_extract(review_json, '$.grind_setting') IS NOT NULL
                   OR (setting IS NOT NULL AND (nullif(grinder, '') IS NULL OR grinder = mill)))
        )
        SELECT name, min(value) FROM recorded WHERE recency = 1
        GROUP BY name HAVING min(value) = max(value)
    """, (shot["source_instance"], shot["shot_timestamp_utc"]))
    return {name: value for name, value in rows
            if _valid_name(name) and 0 < len(value) <= 120 and value.isprintable()}


def _history(db: sqlite3.Connection, source: str, name: str) -> tuple[list[str], str]:
    rows = db.execute("""
        SELECT source_shot_id, current_revision_id, version, profile_title
        FROM lab_shots
        WHERE source_instance = ? AND soft_deleted_at IS NULL AND state IN ('pending', 'accepted')
          AND mill IS NULL AND (setting IS NOT NULL OR json_extract(review_json, '$.grind_setting') IS NOT NULL)
        ORDER BY source_shot_id
    """, (source,))
    shots = [(key, revision, version) for key, revision, version, title in rows
             if title and title.strip() and not is_maintenance(title)]
    token = sha256_hex(canonical_json([source, name, shots]))
    return [shot[0] for shot in shots], token


def catalog(db: sqlite3.Connection, source: str) -> dict:
    default = _default_at(db, source, utc_now_iso())
    rows = db.execute("""
        WITH names(name, uses, favorite, origin) AS (
            SELECT name, 0, 1, 0 FROM grinder_profiles WHERE source_instance = :source
            UNION ALL
            SELECT json_extract(details, '$.name'), 0, 0, CASE kind WHEN 'grinders' THEN 2 ELSE 1 END
            FROM source_catalog WHERE source_instance = :source AND kind IN ('grinders', 'dial-grinders')
            UNION ALL
            SELECT json_extract(details, '$.grinder'), 0, 0, 0 FROM bean_batches WHERE source_instance = :source
            UNION ALL
            SELECT trim(CASE WHEN state = 'stale' THEN grinder ELSE mill END), 1, 0, 0
            FROM lab_shots WHERE source_instance = :source AND soft_deleted_at IS NULL
        )
        SELECT name, sum(uses) AS shots, max(favorite) AS saved, max(origin) FROM names
        WHERE name IS NOT NULL GROUP BY name
        ORDER BY name IS :chosen DESC, saved DESC, shots DESC, name COLLATE NOCASE, name
    """, {"source": source, "chosen": default})
    items = []
    for name, count, saved, origin in rows:
        if _valid_name(name):
            item = {"name": name, "count": count, "favorite": bool(saved)}
            if origin == 2:
                item["decaid"] = True
            elif origin == 1:
                item["dial"] = True
            items.append(item)
    result = {"source_instance": source, "default": default, "items": items}
    if default:
        keys, token = _history(db, source, default)
        if keys:
            result["history"] = {"count": len(keys), "token": token}
    return result


def save(db: sqlite3.Connection, source: str, payload: dict) -> dict:
    required = {"source_instance", "name"}
    actions = (required | {"favorite"}, required | {"default"}, required | {"link_history"})
    if (not isinstance(payload, dict) or payload.keys() not in actions
            or payload["source_instance"] != source or not _valid_name(payload["name"])):
        raise ValueError("invalid grinder profile")
    name = payload["name"]
    if "link_history" in payload:
        if not isinstance(payload["link_history"], str):
            raise ValueError("invalid history token")
        if _default_at(db, source, utc_now_iso()) != name:
            raise ReviewConflict
        keys, token = _history(db, source, name)
        if not keys or token != payload["link_history"]:
            raise ReviewConflict
        db.executemany("INSERT INTO grinder_links VALUES (?, ?, ?)", ((source, key, name) for key in keys))
        return {**catalog(db, source), "linked_count": len(keys)}
    enabled = payload.get("default", payload.get("favorite"))
    if type(enabled) is not bool:
        raise ValueError("invalid grinder profile")
    key = (source, name)
    if enabled:
        db.execute("INSERT INTO grinder_profiles (source_instance, name) VALUES (?, ?) ON CONFLICT DO NOTHING", key)
    elif "favorite" in payload:
        db.execute("DELETE FROM grinder_profiles WHERE source_instance=? AND name=?", key)
    now = utc_now_iso()
    current = _default_at(db, source, now)
    if (payload.get("default") and current != name) or (not enabled and current == name):
        db.execute("""INSERT INTO grinder_defaults VALUES (?, ?, ?)
                      ON CONFLICT(source_instance, since) DO UPDATE SET name=excluded.name""",
                   (source, now, name if enabled else None))
    return catalog(db, source)
