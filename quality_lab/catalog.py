from __future__ import annotations

import logging
import sqlite3
from datetime import datetime

from .canonical import SourceDataError, canonical_json
from .client import CATALOGS, DecaidClient, DecaidClientError


def _text(value: object) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > 120 or not text.isprintable():
        raise SourceDataError("invalid catalog field")
    return text


def _details(kind: str, item: dict) -> dict:
    if kind == "grinders":
        return {"name": _text(item.get("model"))}
    if kind == "beans":
        details = {"name": _text(item.get("name"))}
        optional = {"roaster": "roaster", "processing": "process"}
    else:
        details = {"bean_id": _text(item.get("beanId"))}
        optional = {"roastLevel": "level"}
        if item.get("roastDate"):
            stamp = _text(item["roastDate"]).replace("Z", "+00:00")
            details["roast_date"] = datetime.fromisoformat(stamp).date().isoformat()
    for field, key in optional.items():
        if item.get(field):
            details[key] = _text(item[field])
    return details


def _entries(kind: str, items: list[dict]) -> dict[str, str]:
    entries = {}
    for item in items:
        if item.get("archived") is True:
            continue
        key = _text(item.get("id"))
        if key in entries or item.get("archived", False) is not False:
            raise SourceDataError("invalid catalog entry")
        entries[key] = canonical_json(_details(kind, item))
    return entries


def refresh(db: sqlite3.Connection, client: DecaidClient, source: str) -> bool:
    changes = {}
    for kind in CATALOGS:
        try:
            entries = _entries(kind, client.get_catalog(kind))
        except (DecaidClientError, ValueError, OverflowError) as exc:
            logging.warning("Keeping previous Decaid %s list (%s)", kind, type(exc).__name__)
            continue
        previous = dict(db.execute("SELECT id, details FROM source_catalog WHERE source_instance=? AND kind=?",
                                   (source, kind)))
        if entries != previous:
            changes[kind] = entries
    if not changes:
        return False
    with db:
        db.execute("BEGIN IMMEDIATE")
        for kind, entries in changes.items():
            db.execute("DELETE FROM source_catalog WHERE source_instance=? AND kind=?", (source, kind))
            db.executemany("INSERT INTO source_catalog VALUES (?, ?, ?, ?)",
                           ((source, kind, key, details) for key, details in entries.items()))
    return True
