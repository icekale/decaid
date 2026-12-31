from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing, contextmanager
from tempfile import TemporaryFile
from typing import Any, Callable, Iterator, Sequence, TextIO

from . import beans, catalog, grinders, notify
from .canonical import (
    SourceDataError,
    canonical_json,
    canonical_shot_hash,
    sha256_hex,
    feature_input_hash,
    shot_id_from_shot,
)
from .client import DecaidClient, DecaidNotFoundError
from .reviews import index_revision
from .store import (
    get_or_compute_telemetry,
    get_revision_by_hash,
    get_shot_row,
    insert_revision,
    save_sync_state,
    shot_metadata,
    shot_savepoint,
)
from .time_utils import utc_now_iso

LOGGER = logging.getLogger("quality_lab.sync")


class SyncInProgress(RuntimeError):
    pass


class SyncFatalError(RuntimeError):
    def __init__(self, message: str, summary: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.summary = summary


def _error_text(exc: BaseException, limit: int = 300) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text[:limit]


def _new_counters() -> dict[str, int]:
    return {
        "listed": 0,
        "duplicate_ids": 0,
        "processed": 0,
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "restored": 0,
        "soft_deleted": 0,
        "not_found": 0,
        "revision_created": 0,
        "feature_computed": 0,
        "feature_reused": 0,
    }


@contextmanager
def sync_lock(connection: sqlite3.Connection) -> Iterator[None]:
    path = connection.execute("PRAGMA database_list").fetchone()[2]
    lock_path = f"{path}.sync-lock.sqlite3" if path else ":memory:"
    with closing(sqlite3.connect(lock_path, timeout=0)) as guard:
        timeout = connection.execute("PRAGMA busy_timeout").fetchone()[0]
        try:
            guard.execute("BEGIN EXCLUSIVE")
            connection.execute("PRAGMA busy_timeout = 0")
            connection.execute("BEGIN IMMEDIATE")
            connection.rollback()
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise SyncInProgress("a sync or database write is already running") from exc
            raise
        finally:
            connection.execute(f"PRAGMA busy_timeout = {timeout}")
        yield


def perform_sync(
    connection: sqlite3.Connection,
    client: DecaidClient,
    source_instance: str,
    *,
    now_factory: Callable[[], str] = utc_now_iso,
    confirm_deletions: str | None = None,
    destinations: Sequence[notify.Destination] = (),
) -> dict[str, Any]:
    with sync_lock(connection):
        summary = _sync(connection, client, source_instance, now_factory, confirm_deletions, destinations)
        if summary["status"] == "ok":
            catalog.refresh(connection, client, source_instance)
        return summary


def _sync(connection: sqlite3.Connection, client: DecaidClient, source_instance: str,
          now_factory: Callable[[], str], confirm_deletions: str | None,
          destinations: Sequence[notify.Destination] = ()) -> dict[str, Any]:
    started_at = now_factory()
    with TemporaryFile(mode="w+", encoding="utf-8") as staged, connection:
        try:
            raw_ids = client.get_shot_ids()
        except Exception as exc:
            connection.execute("BEGIN IMMEDIATE")
            message = _error_text(exc)
            summary = {
                "source_instance": source_instance,
                "status": "failed",
                "started_at": started_at,
                "finished_at": now_factory(),
                "error": message,
            }
            errors = [{"shot_id": None, "error": message}]
        else:
            summary = reconcile(
                connection, client, source_instance, raw_ids, started_at, now_factory, staged, confirm_deletions,
                destinations=destinations,
            )
            errors = summary["errors"]
        save_sync_state(
            connection,
            source_instance,
            attempted_at=started_at,
            success_at=summary["finished_at"] if summary["status"] == "ok" else None,
            status=summary["status"],
            summary={key: value for key, value in summary.items() if key != "errors"},
            errors=errors,
            now=summary["finished_at"],
        )
    if summary["status"] == "failed":
        raise SyncFatalError(summary["error"], summary)
    return summary


def reconcile(
    connection: sqlite3.Connection,
    client: DecaidClient,
    source_instance: str,
    raw_ids: list[str],
    started_at: str,
    now_factory: Callable[[], str],
    staged: TextIO,
    confirm_deletions: str | None = None,
    *,
    incremental: bool = False,
    destinations: Sequence[notify.Destination] = (),
) -> dict[str, Any]:
    counters = _new_counters()
    errors = []
    listed_set = set(raw_ids)
    unique_ids = sorted(listed_set)
    counters["listed"] = len(unique_ids)
    counters["duplicate_ids"] = len(raw_ids) - len(unique_ids)

    for shot_id in unique_ids:
        try:
            shot = client.get_shot(shot_id)
            returned_id = shot_id_from_shot(shot)
            if returned_id != shot_id:
                raise SourceDataError(
                    f"Decaid shot {shot_id} response id does not match request"
                )
            canonical_text, canonical_hash = canonical_shot_hash(shot)
            input_hash = feature_input_hash(shot)
        except DecaidNotFoundError:
            counters["not_found"] += 1
            if incremental:
                errors.append({"shot_id": shot_id, "error": "listed shot is unavailable"})
            listed_set.discard(shot_id)
            continue
        except Exception as exc:
            errors.append({"shot_id": shot_id, "error": _error_text(exc)})
            continue

        staged.write(f"{canonical_hash}\t{input_hash}\t{canonical_text}\n")

    staged.seek(0)
    connection.execute("BEGIN IMMEDIATE")
    disappeared = []
    if not incremental:
        active = connection.execute(
            """SELECT source_shot_id, current_revision_id FROM source_shots
               WHERE source_instance = ? AND soft_deleted_at IS NULL ORDER BY source_shot_id""",
            (source_instance,),
        ).fetchall()
        missing = [(row[0], row[1]) for row in active if row[0] not in listed_set]
        disappeared = [shot_id for shot_id, _ in missing]
        single_confirmed_404 = len(missing) == 1 and missing[0][0] in raw_ids
        if len(missing) * 2 > len(active) and not single_confirmed_404:
            token = sha256_hex(canonical_json([source_instance, missing, unique_ids]))
            if confirm_deletions != token:
                errors.append({"shot_id": None, "error": "majority of active shots missing, batch held"})
                return {
                    "source_instance": source_instance,
                    "status": "partial",
                    "started_at": started_at,
                    "finished_at": now_factory(),
                    **counters,
                    "held_deletions": len(missing),
                    "deletion_token": token,
                    "error_count": len(errors),
                    "errors": errors,
                }

    new_shots: list[notify.NewShot] = []
    for line in staged:
        canonical_hash, input_hash, canonical_text = line.rstrip("\n").split("\t", 2)
        shot = json.loads(canonical_text)
        shot_id = shot["id"]
        try:
            with shot_savepoint(connection):
                now = now_factory()
                existing_shot = get_shot_row(connection, source_instance, shot_id)
                existing_revision = get_revision_by_hash(
                    connection, source_instance, shot_id, canonical_hash
                )
                same_as_current = (
                    existing_shot is not None
                    and existing_revision is not None
                    and existing_shot["current_revision_id"] == existing_revision["id"]
                )

                if existing_shot is None:
                    connection.execute(
                        """
                        INSERT INTO source_shots (
                            source_instance, source_shot_id, first_seen_at, last_seen_at
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (source_instance, shot_id, now, now),
                    )

                if existing_revision is None:
                    revision_id = insert_revision(
                        connection,
                        source_instance=source_instance,
                        shot_id=shot_id,
                        canonical_json_text=canonical_text,
                        canonical_hash=canonical_hash,
                        feature_input_hash=input_hash,
                        shot=shot,
                        fetched_at=now,
                    )
                else:
                    revision_id = int(existing_revision["id"])
                    input_hash = existing_revision["feature_input_hash"]

                telemetry, computed = get_or_compute_telemetry(
                    connection,
                    source_instance,
                    shot_id,
                    input_hash,
                    shot,
                    now=now,
                )
                if existing_revision is None or computed:
                    index_revision(connection, revision_id, shot, telemetry)
                timestamp, timestamp_utc, profile_title = shot_metadata(shot)
                restored = existing_shot is not None and existing_shot["soft_deleted_at"] is not None
                connection.execute(
                    """
                    UPDATE source_shots
                    SET current_revision_id = ?, shot_timestamp = ?, shot_timestamp_utc = ?,
                        profile_title = ?, last_seen_at = ?, soft_deleted_at = NULL
                    WHERE source_instance = ? AND source_shot_id = ?
                    """,
                    (
                        revision_id,
                        timestamp,
                        timestamp_utc,
                        profile_title,
                        now,
                        source_instance,
                        shot_id,
                    ),
                )

                if existing_shot is None:
                    beans.link_new(connection, source_instance, shot_id)
                    grinders.link_new(connection, source_instance, shot_id, timestamp_utc, profile_title)

            if existing_shot is None:
                new_shots.append(notify.NewShot(shot_id, timestamp_utc, input_hash))
            elif restored:
                notify.cancel_pending(connection, source_instance, shot_id, "restored")
            counters["processed"] += 1
            counters["feature_computed" if computed else "feature_reused"] += 1
            if existing_revision is None:
                counters["revision_created"] += 1
            if existing_shot is None:
                counters["created"] += 1
            elif same_as_current:
                counters["unchanged"] += 1
            else:
                counters["updated"] += 1
            if restored:
                counters["restored"] += 1
        except Exception as exc:
            errors.append({"shot_id": shot_id, "error": _error_text(exc)})

    if disappeared:
        now = now_factory()
        connection.executemany(
            """
            UPDATE source_shots SET soft_deleted_at = ?
            WHERE source_instance = ? AND source_shot_id = ?
            """,
            ((now, source_instance, shot_id) for shot_id in disappeared),
        )
        counters["soft_deleted"] = len(disappeared)

    status = "partial" if errors else "ok"
    finished_at = now_factory()
    notify.queue_new_shots(connection, source_instance, new_shots, destinations, finished_at)
    if status == "ok":
        notify.establish_baseline(connection, source_instance, finished_at)
    LOGGER.info(
        "sync source=%s status=%s listed=%d created=%d updated=%d unchanged=%d "
        "soft_deleted=%d errors=%d",
        source_instance,
        status,
        counters["listed"],
        counters["created"],
        counters["updated"],
        counters["unchanged"],
        counters["soft_deleted"],
        len(errors),
    )
    return {
        "source_instance": source_instance,
        "status": status,
        "started_at": started_at,
        "finished_at": finished_at,
        **counters,
        "error_count": len(errors),
        "errors": errors,
    }
