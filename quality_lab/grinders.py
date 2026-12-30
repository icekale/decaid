from __future__ import annotations

import sqlite3

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS grinder_profiles (
    source_instance TEXT NOT NULL, name TEXT NOT NULL,
    PRIMARY KEY (source_instance, name)
);
"""


def _valid_name(name: object) -> bool:
    return isinstance(name, str) and 0 < len(name) <= 120 and name.isprintable() and name == name.strip()


def catalog(db: sqlite3.Connection, source: str) -> dict:
    rows = db.execute("""
        WITH names(name, uses, favorite) AS (
            SELECT name, 0, 1 FROM grinder_profiles WHERE source_instance = :source
            UNION ALL
            SELECT json_extract(details, '$.grinder'), 0, 0 FROM bean_batches WHERE source_instance = :source
            UNION ALL
            SELECT trim(CASE WHEN state = 'stale' THEN grinder ELSE mill END), 1, 0
            FROM lab_shots WHERE source_instance = :source AND soft_deleted_at IS NULL
        )
        SELECT name, sum(uses) AS shots, max(favorite) AS saved FROM names
        WHERE name IS NOT NULL GROUP BY name ORDER BY saved DESC, shots DESC, name COLLATE NOCASE, name
    """, {"source": source})
    items = [{"name": name, "count": count, "favorite": bool(saved)}
             for name, count, saved in rows if _valid_name(name)]
    return {"source_instance": source, "items": items}


def save(db: sqlite3.Connection, source: str, payload: dict) -> dict:
    if (not isinstance(payload, dict) or payload.keys() != {"source_instance", "name", "favorite"}
            or payload["source_instance"] != source or not _valid_name(payload["name"])
            or type(payload["favorite"]) is not bool):
        raise ValueError("invalid grinder profile")
    key = (source, payload["name"])
    if payload["favorite"]:
        db.execute("INSERT INTO grinder_profiles (source_instance, name) VALUES (?, ?) ON CONFLICT DO NOTHING", key)
    else:
        db.execute("DELETE FROM grinder_profiles WHERE source_instance=? AND name=?", key)
    return catalog(db, source)
