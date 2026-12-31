from __future__ import annotations

import json
import sqlite3
import time
from tempfile import TemporaryFile
from typing import Any, Sequence

from . import catalog, notify
from .client import DecaidClient, DecaidClientError
from .sync import reconcile, sync_lock
from .time_utils import utc_now_iso

ID_CHECK_SECONDS = 300


class IncrementalSync:
    def __init__(self, client: DecaidClient, source: str, destinations: Sequence[notify.Destination] = ()):
        self.client = client
        self.source = source
        self.destinations = tuple(destinations)
        self.etag: str | None = None
        self.dial_catalog = catalog.DialCatalog()
        self.catalog_ready = False
        self.next_id_check = 0.0

    def poll(self, db: sqlite3.Connection) -> dict[str, Any]:
        with sync_lock(db):
            started_at = utc_now_iso()
            previous = self.etag
            self.etag = None
            recent, validator = self.client.get_recent_shots(previous)
            summary: dict[str, Any] = {"status": "ok", "processed": 0}
            check_ids = recent is not None or time.monotonic() >= self.next_id_check
            if check_ids:
                pending = self._pending(db, recent or [])
                self.catalog_ready = pending is not None
                if pending:
                    with TemporaryFile(mode="w+", encoding="utf-8") as staged, db:
                        summary = reconcile(db, self.client, self.source, pending, started_at,
                                            utc_now_iso, staged, incremental=True, destinations=self.destinations)
                self.next_id_check = time.monotonic() + ID_CHECK_SECONDS
            if summary["status"] == "ok":
                if self.catalog_ready:
                    summary["catalog_changed"] = catalog.refresh(db, self.client, self.source,
                                                                 profiles=check_ids, dial=self.dial_catalog)
                self.etag = validator
                if not notify.has_baseline(db, self.source):
                    notify.establish_baseline(db, self.source, started_at)
            summary["not_modified"] = recent is None
            return summary

    def _pending(self, db: sqlite3.Connection, recent: list[dict]) -> list[str] | None:
        listed = set(self.client.get_shot_ids())
        rows = db.execute(
            "SELECT source_shot_id FROM source_shots WHERE source_instance = ? AND soft_deleted_at IS NULL",
            (self.source,),
        )
        active = {row[0] for row in rows}
        if active and listed and active.isdisjoint(listed):
            raise DecaidClientError("Decaid history has no IDs in common with this source")
        pending = listed - active
        for item in recent:
            shot_id = item["id"]
            if shot_id not in listed:
                raise DecaidClientError("recent shot missing from Decaid ID list")
            if shot_id in pending:
                continue
            row = db.execute(
                """SELECT r.canonical_json FROM source_shots s
                   JOIN source_shot_revisions r ON r.id = s.current_revision_id
                   WHERE s.source_instance = ? AND s.source_shot_id = ?""",
                (self.source, shot_id),
            ).fetchone()
            if row is None:
                pending.add(shot_id)
                continue
            stored = json.loads(row[0])
            stored.pop("measurements", None)
            if stored != item:
                pending.add(shot_id)
        if active and not listed:
            return None
        return sorted(pending)
