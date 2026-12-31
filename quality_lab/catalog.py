from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime

from .canonical import SourceDataError, canonical_json
from .client import CATALOGS, DecaidClient, DecaidClientError, DecaidNotFoundError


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


class DialCatalog:
    def __init__(self):
        self.etag: str | None = None
        self.entries: dict[str, dict[str, str]] = {}

    def read(self, client: DecaidClient) -> dict[str, dict[str, str]]:
        snapshots, validator = client.get_dial_catalog(self.etag)
        if snapshots is None:
            return self.entries
        entries: dict[str, dict[str, str]] = {"dial-beans": {}, "dial-grinders": {}}
        for key, snapshot in snapshots.items():
            if not re.fullmatch(r"[0-9a-f]{32}", key) or not isinstance(snapshot, dict):
                raise SourceDataError("invalid Trace Pro snapshot")
            for field, kind in (("bags", "dial-beans"), ("grinders", "dial-grinders")):
                values = snapshot.get(field)
                if not isinstance(values, list):
                    raise SourceDataError("invalid Trace Pro list")
                for value in values:
                    name = _text(value)
                    entries[kind][name] = canonical_json({"name": name})
        self.etag = validator
        self.entries = entries
        return entries


def refresh(db: sqlite3.Connection, client: DecaidClient, source: str, *,
            profiles: bool = True, dial: DialCatalog | None = None) -> bool:
    lists = {}
    for kind in CATALOGS if profiles else ():
        try:
            lists[kind] = _entries(kind, client.get_catalog(kind))
        except (DecaidClientError, ValueError, OverflowError) as exc:
            logging.warning("Keeping previous Decaid %s list (%s)", kind, type(exc).__name__)
    try:
        lists.update((dial or DialCatalog()).read(client))
    except DecaidNotFoundError:
        pass
    except (DecaidClientError, ValueError) as exc:
        if profiles:
            logging.warning("Keeping previous Trace Pro lists (%s)", type(exc).__name__)
    changes = {}
    for kind, entries in lists.items():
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
