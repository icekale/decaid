from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo

from . import (advice, batches, beans, diagnostics, experiments, golden, insights, llm, notify, prediction,
               reports, reviews, sessions)
from .canonical import canonical_json
from .features import (
    EXTRACTOR_VERSION,
    FEATURE_SCHEMA_VERSION,
    apply_outcome,
    extract_outcome_labels,
    extract_telemetry,
    review_curve,
)
from .profiles import display_name
from .rules import evaluate
from .time_utils import local_datetime, parse_iso_datetime, to_utc_iso

SCHEMA_VERSION = 11

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS source_catalog (
    source_instance TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL, details TEXT NOT NULL,
    PRIMARY KEY (source_instance, kind, id)
);

CREATE TABLE IF NOT EXISTS source_shots (
    source_instance TEXT NOT NULL,
    source_shot_id TEXT NOT NULL,
    current_revision_id INTEGER,
    shot_timestamp TEXT,
    shot_timestamp_utc TEXT,
    profile_title TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    soft_deleted_at TEXT,
    PRIMARY KEY (source_instance, source_shot_id)
);

CREATE TABLE IF NOT EXISTS source_shot_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_instance TEXT NOT NULL,
    source_shot_id TEXT NOT NULL,
    canonical_hash TEXT NOT NULL,
    feature_input_hash TEXT NOT NULL,
    canonical_json TEXT NOT NULL,
    shot_timestamp TEXT,
    shot_timestamp_utc TEXT,
    profile_title TEXT,
    fetched_at TEXT NOT NULL,
    UNIQUE (source_instance, source_shot_id, canonical_hash),
    FOREIGN KEY (source_instance, source_shot_id)
        REFERENCES source_shots (source_instance, source_shot_id)
);

CREATE INDEX IF NOT EXISTS idx_source_shot_revisions_shot
    ON source_shot_revisions (source_instance, source_shot_id, id);

CREATE TRIGGER IF NOT EXISTS source_shot_revisions_no_update
BEFORE UPDATE ON source_shot_revisions
BEGIN
    SELECT RAISE(ABORT, 'source_shot_revisions rows are immutable');
END;

CREATE TRIGGER IF NOT EXISTS source_shot_revisions_no_delete
BEFORE DELETE ON source_shot_revisions
BEGIN
    SELECT RAISE(ABORT, 'source_shot_revisions rows are immutable');
END;

CREATE TABLE IF NOT EXISTS shot_features (
    source_instance TEXT NOT NULL,
    source_shot_id TEXT NOT NULL,
    feature_input_hash TEXT NOT NULL,
    extractor_version TEXT NOT NULL,
    features_json TEXT NOT NULL,
    computed_at TEXT NOT NULL,
    PRIMARY KEY (
        source_instance,
        source_shot_id,
        feature_input_hash,
        extractor_version
    ),
    FOREIGN KEY (source_instance, source_shot_id)
        REFERENCES source_shots (source_instance, source_shot_id)
);

CREATE TABLE IF NOT EXISTS outcome_labels (
    revision_id INTEGER PRIMARY KEY,
    actual_yield REAL,
    yield_source TEXT NOT NULL,
    yield_status TEXT NOT NULL,
    yield_invalid_reason TEXT,
    actual_dose_weight REAL,
    dose_source TEXT NOT NULL,
    dose_status TEXT NOT NULL,
    dose_invalid_reason TEXT,
    drink_tds REAL,
    drink_ey REAL,
    enjoyment REAL,
    annotations_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (revision_id) REFERENCES source_shot_revisions (id)
);

CREATE TRIGGER IF NOT EXISTS outcome_labels_no_update
BEFORE UPDATE ON outcome_labels
BEGIN
    SELECT RAISE(ABORT, 'outcome_labels rows are immutable');
END;

CREATE TRIGGER IF NOT EXISTS outcome_labels_no_delete
BEFORE DELETE ON outcome_labels
BEGIN
    SELECT RAISE(ABORT, 'outcome_labels rows are immutable');
END;

CREATE TABLE IF NOT EXISTS sync_state (
    source_instance TEXT PRIMARY KEY,
    last_attempt_at TEXT,
    last_success_at TEXT,
    status TEXT NOT NULL,
    summary_json TEXT,
    errors_json TEXT,
    updated_at TEXT NOT NULL
);
"""


def connect(db_path: str | Path, timezone: str = "Asia/Shanghai", *, check_same_thread: bool = True) -> sqlite3.Connection:
    zone = ZoneInfo(timezone)

    def local_day(stamp):
        local = local_datetime(stamp, zone)
        return local.date().isoformat() if local else None

    path_text = str(db_path)
    if path_text != ":memory:":
        Path(path_text).expanduser().parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path_text, timeout=30.0, isolation_level=None, check_same_thread=check_same_thread)
    connection.row_factory = sqlite3.Row
    connection.create_function("local_day", 1, local_day, deterministic=True)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    if path_text != ":memory:":
        connection.execute("PRAGMA journal_mode = WAL")
    return connection


def init_db(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"database schema version {version} is newer than supported {SCHEMA_VERSION}"
        )
    with connection:
        if version < SCHEMA_VERSION:
            connection.executescript("BEGIN IMMEDIATE;" + SCHEMA_SQL + reviews.SCHEMA_SQL
                                     + diagnostics.SCHEMA_SQL + beans.SCHEMA_SQL + batches.SCHEMA_SQL
                                     + experiments.SCHEMA_SQL + notify.SCHEMA_SQL + sessions.SCHEMA_SQL
                                     + llm.SCHEMA_SQL)
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.execute("""CREATE INDEX IF NOT EXISTS idx_active_shots_utc
                              ON source_shots(source_instance, shot_timestamp_utc, source_shot_id)
                              WHERE soft_deleted_at IS NULL AND shot_timestamp_utc IS NOT NULL""")
        missing = connection.execute(
            """SELECT r.id FROM source_shot_revisions r
               LEFT JOIN shot_index i ON i.revision_id = r.id
               LEFT JOIN curve_index c ON c.revision_id = r.id
               LEFT JOIN shot_features f ON r.source_instance = f.source_instance
                   AND r.source_shot_id = f.source_shot_id AND r.feature_input_hash = f.feature_input_hash
                   AND f.extractor_version = ?
               WHERE i.revision_id IS NULL OR c.rule_version IS NOT ? OR CASE WHEN json_valid(f.features_json)
                   THEN json_extract(f.features_json, '$.schema_version') IS NOT ? ELSE 1 END""",
            (EXTRACTOR_VERSION, diagnostics.VERSION, FEATURE_SCHEMA_VERSION),
        ).fetchall()
        if missing and not connection.in_transaction:
            connection.execute("BEGIN IMMEDIATE")
        for (revision_id,) in missing:
            row = get_revision_by_id(connection, revision_id)
            features = features_for_revision(
                connection, row["source_instance"], row["source_shot_id"], row, cache=True
            )
            reviews.index_revision(connection, row["id"], json.loads(row["canonical_json"]), features)


@contextmanager
def shot_savepoint(connection: sqlite3.Connection) -> Iterator[None]:
    connection.execute("SAVEPOINT shot")
    try:
        yield
    except BaseException:
        connection.execute("ROLLBACK TO shot")
        raise
    finally:
        connection.execute("RELEASE shot")


def _now(now: str | None) -> str:
    if now is not None:
        return now
    from .time_utils import utc_now_iso

    return utc_now_iso()


def _parse_json(text: str | None) -> Any:
    if text is None:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def save_sync_state(
    connection: sqlite3.Connection,
    source_instance: str,
    *,
    attempted_at: str,
    success_at: str | None,
    status: str,
    summary: dict[str, Any],
    errors: list[dict[str, Any]],
    now: str | None = None,
) -> None:
    existing = connection.execute(
        "SELECT last_success_at FROM sync_state WHERE source_instance = ?",
        (source_instance,),
    ).fetchone()
    preserved_success = existing["last_success_at"] if existing else None
    final_success = success_at if success_at is not None else preserved_success
    connection.execute(
        """
        INSERT INTO sync_state (
            source_instance, last_attempt_at, last_success_at, status,
            summary_json, errors_json, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_instance) DO UPDATE SET
            last_attempt_at = excluded.last_attempt_at,
            last_success_at = excluded.last_success_at,
            status = excluded.status,
            summary_json = excluded.summary_json,
            errors_json = excluded.errors_json,
            updated_at = excluded.updated_at
        """,
        (
            source_instance,
            attempted_at,
            final_success,
            status,
            canonical_json(summary),
            canonical_json(errors),
            now or attempted_at,
        ),
    )


def get_sync_state(connection: sqlite3.Connection, source_instance: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM sync_state WHERE source_instance = ?",
        (source_instance,),
    ).fetchone()
    if row is None:
        return None
    return {
        "source_instance": row["source_instance"],
        "last_attempt_at": row["last_attempt_at"],
        "last_success_at": row["last_success_at"],
        "status": row["status"],
        "summary": _parse_json(row["summary_json"]),
        "errors": _parse_json(row["errors_json"]) or [],
        "updated_at": row["updated_at"],
    }


def shot_metadata(shot: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    timestamp = shot.get("timestamp") if isinstance(shot.get("timestamp"), str) else None
    parsed = parse_iso_datetime(timestamp)
    timestamp_utc = to_utc_iso(parsed) if parsed is not None and parsed.tzinfo else None
    profile_title: str | None = None
    workflow = shot.get("workflow")
    if isinstance(workflow, dict):
        profile = workflow.get("profile")
        if isinstance(profile, dict) and isinstance(profile.get("title"), str):
            profile_title = profile["title"]
    return timestamp, timestamp_utc, profile_title


def get_shot_row(
    connection: sqlite3.Connection,
    source_instance: str,
    shot_id: str,
) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM source_shots WHERE source_instance = ? AND source_shot_id = ?",
        (source_instance, shot_id),
    ).fetchone()


def get_revision_by_hash(
    connection: sqlite3.Connection,
    source_instance: str,
    shot_id: str,
    canonical_hash: str,
) -> sqlite3.Row | None:
    return connection.execute(
        """
        SELECT * FROM source_shot_revisions
        WHERE source_instance = ? AND source_shot_id = ? AND canonical_hash = ?
        """,
        (source_instance, shot_id, canonical_hash),
    ).fetchone()


def get_revision_by_id(connection: sqlite3.Connection, revision_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM source_shot_revisions WHERE id = ?",
        (revision_id,),
    ).fetchone()


def get_outcome_row(connection: sqlite3.Connection, revision_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM outcome_labels WHERE revision_id = ?",
        (revision_id,),
    ).fetchone()


def insert_revision(
    connection: sqlite3.Connection,
    *,
    source_instance: str,
    shot_id: str,
    canonical_json_text: str,
    canonical_hash: str,
    feature_input_hash: str,
    shot: dict[str, Any],
    fetched_at: str,
) -> int:
    timestamp, timestamp_utc, profile_title = shot_metadata(shot)
    cursor = connection.execute(
        """
        INSERT INTO source_shot_revisions (
            source_instance, source_shot_id, canonical_hash, feature_input_hash,
            canonical_json, shot_timestamp, shot_timestamp_utc, profile_title, fetched_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source_instance,
            shot_id,
            canonical_hash,
            feature_input_hash,
            canonical_json_text,
            timestamp,
            timestamp_utc,
            profile_title,
            fetched_at,
        ),
    )
    revision_id = int(cursor.lastrowid)
    labels = extract_outcome_labels(shot)
    annotations = shot.get("annotations")
    annotation_text = canonical_json(annotations) if annotations is not None else "null"
    connection.execute(
        """
        INSERT INTO outcome_labels (
            revision_id, actual_yield, yield_source, yield_status, yield_invalid_reason,
            actual_dose_weight, dose_source, dose_status, dose_invalid_reason,
            drink_tds, drink_ey, enjoyment, annotations_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            revision_id,
            labels["actual_yield"],
            labels["yield_source"],
            labels["yield_status"],
            labels["yield_invalid_reason"],
            labels["actual_dose_weight"],
            labels["dose_source"],
            labels["dose_status"],
            labels["dose_invalid_reason"],
            labels["drink_tds"],
            labels["drink_ey"],
            labels["enjoyment"],
            annotation_text,
            fetched_at,
        ),
    )
    return revision_id


def labels_from_row(row: sqlite3.Row | None) -> dict[str, Any]:
    if row is None:
        return extract_outcome_labels({})
    return {
        "actual_yield": row["actual_yield"],
        "yield_source": row["yield_source"],
        "yield_status": row["yield_status"],
        "yield_invalid_reason": row["yield_invalid_reason"],
        "actual_dose_weight": row["actual_dose_weight"],
        "dose_source": row["dose_source"],
        "dose_status": row["dose_status"],
        "dose_invalid_reason": row["dose_invalid_reason"],
        "drink_tds": row["drink_tds"],
        "drink_ey": row["drink_ey"],
        "enjoyment": row["enjoyment"],
    }


def get_or_compute_telemetry(
    connection: sqlite3.Connection,
    source_instance: str,
    shot_id: str,
    feature_input_hash: str,
    shot: dict[str, Any],
    now: str | None = None,
    *,
    cache: bool = True,
) -> tuple[dict[str, Any], bool]:
    row = connection.execute(
        """
        SELECT features_json, extractor_version FROM shot_features
        WHERE source_instance = ? AND source_shot_id = ?
          AND feature_input_hash = ? AND extractor_version = ?
        """,
        (source_instance, shot_id, feature_input_hash, EXTRACTOR_VERSION),
    ).fetchone()
    if row is not None:
        parsed = _parse_json(row["features_json"])
        if isinstance(parsed, dict) and parsed.get("schema_version") == FEATURE_SCHEMA_VERSION:
            return parsed, False
    telemetry = extract_telemetry(shot)
    if not cache:
        return telemetry, True
    features_text = canonical_json(telemetry)
    connection.execute(
        """
        INSERT INTO shot_features (
            source_instance, source_shot_id, feature_input_hash,
            extractor_version, features_json, computed_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_instance, source_shot_id, feature_input_hash, extractor_version)
        DO UPDATE SET features_json = excluded.features_json, computed_at = excluded.computed_at
        """,
        (
            source_instance,
            shot_id,
            feature_input_hash,
            EXTRACTOR_VERSION,
            features_text,
            _now(now),
        ),
    )
    return telemetry, True


def features_for_revision(
    connection: sqlite3.Connection,
    source_instance: str,
    shot_id: str,
    revision: sqlite3.Row,
    now: str | None = None,
    *,
    cache: bool = False,
) -> dict[str, Any]:
    shot = json.loads(revision["canonical_json"])
    telemetry, _ = get_or_compute_telemetry(
        connection,
        source_instance,
        shot_id,
        revision["feature_input_hash"],
        shot,
        now,
        cache=cache,
    )
    labels = labels_from_row(get_outcome_row(connection, revision["id"]))
    return apply_outcome(telemetry, labels)


def list_source_shots(
    connection: sqlite3.Connection,
    source_instance: str,
    *,
    limit: int,
    offset: int,
    include_deleted: bool = False,
) -> tuple[int, list[dict[str, Any]]]:
    where = "s.source_instance = ?"
    parameters: list[Any] = [source_instance]
    if not include_deleted:
        where += " AND s.soft_deleted_at IS NULL"
    total = connection.execute(
        f"SELECT COUNT(*) AS count FROM source_shots s WHERE {where}",
        parameters,
    ).fetchone()["count"]
    rows = connection.execute(
        f"""
        SELECT s.*, r.canonical_hash, r.feature_input_hash, r.fetched_at
        FROM source_shots s
        LEFT JOIN source_shot_revisions r ON r.id = s.current_revision_id
        WHERE {where}
        ORDER BY CASE WHEN s.shot_timestamp_utc IS NULL THEN 1 ELSE 0 END,
                 s.shot_timestamp_utc DESC,
                 s.source_shot_id ASC
        LIMIT ? OFFSET ?
        """,
        (*parameters, limit, offset),
    ).fetchall()
    items = [
        {
            "source_instance": row["source_instance"],
            "source_shot_id": row["source_shot_id"],
            "current_revision_id": row["current_revision_id"],
            "canonical_hash": row["canonical_hash"],
            "feature_input_hash": row["feature_input_hash"],
            "fetched_at": row["fetched_at"],
            "shot_timestamp": row["shot_timestamp"],
            "shot_timestamp_utc": row["shot_timestamp_utc"],
            "profile_title": row["profile_title"],
            "first_seen_at": row["first_seen_at"],
            "last_seen_at": row["last_seen_at"],
            "soft_deleted_at": row["soft_deleted_at"],
            "deleted": row["soft_deleted_at"] is not None,
        }
        for row in rows
    ]
    return int(total), items


def _require_current_shot(
    connection: sqlite3.Connection,
    source_instance: str,
    shot_id: str,
    include_deleted: bool,
) -> tuple[sqlite3.Row, sqlite3.Row]:
    shot_row = get_shot_row(connection, source_instance, shot_id)
    if shot_row is None:
        raise KeyError(shot_id)
    if shot_row["soft_deleted_at"] is not None and not include_deleted:
        raise KeyError(shot_id)
    if shot_row["current_revision_id"] is None:
        raise KeyError(shot_id)
    revision_row = get_revision_by_id(connection, shot_row["current_revision_id"])
    if revision_row is None:
        raise KeyError(shot_id)
    return shot_row, revision_row


def get_source_shot_detail(
    connection: sqlite3.Connection,
    source_instance: str,
    shot_id: str,
    *,
    include_deleted: bool = False,
) -> dict[str, Any]:
    shot_row, revision_row = _require_current_shot(
        connection, source_instance, shot_id, include_deleted
    )
    revision_rows = connection.execute(
        """
        SELECT id, canonical_hash, feature_input_hash, shot_timestamp,
               shot_timestamp_utc, profile_title, fetched_at
        FROM source_shot_revisions
        WHERE source_instance = ? AND source_shot_id = ?
        ORDER BY id ASC
        """,
        (source_instance, shot_id),
    ).fetchall()
    return {
        "source_instance": shot_row["source_instance"],
        "source_shot_id": shot_row["source_shot_id"],
        "canonical_hash": revision_row["canonical_hash"],
        "feature_input_hash": revision_row["feature_input_hash"],
        "fetched_at": revision_row["fetched_at"],
        "shot_timestamp": shot_row["shot_timestamp"],
        "shot_timestamp_utc": shot_row["shot_timestamp_utc"],
        "profile_title": shot_row["profile_title"],
        "first_seen_at": shot_row["first_seen_at"],
        "last_seen_at": shot_row["last_seen_at"],
        "soft_deleted_at": shot_row["soft_deleted_at"],
        "deleted": shot_row["soft_deleted_at"] is not None,
        "shot": json.loads(revision_row["canonical_json"]),
        "revision_count": len(revision_rows),
        "revisions": [dict(row) for row in revision_rows],
    }


def prediction_for(connection: sqlite3.Connection, source: str, shot_id: str) -> dict[str, Any]:
    shot_row, revision = _require_current_shot(connection, source, shot_id, False)
    features = features_for_revision(connection, source, shot_id, revision)
    assessment = evaluate(features)
    estimate, _ = prediction.predict(connection, shot_row, reviews.current(connection, source, shot_id),
                                     features, assessment["data_completeness"]["complete"])
    return estimate


def review_detail(connection: sqlite3.Connection, source: str, shot_id: str,
                  include_deleted: bool, *, window: int = 30, accepted_only: bool = False) -> dict[str, Any]:
    shot_row, revision = _require_current_shot(connection, source, shot_id, include_deleted)
    features = features_for_revision(connection, source, shot_id, revision)
    shot = json.loads(revision["canonical_json"])
    curve, skipped = review_curve(shot)
    review = reviews.current(connection, source, shot_id)
    assessment = evaluate(features)
    target = features["targets"]["target_dose_weight"]
    target_dose = target["value"] if target["valid"] else None
    estimate, samples = prediction.predict(connection, shot_row, review, features, assessment["data_completeness"]["complete"])
    bean = beans.detail(connection, source, shot_id)
    setup = advice.with_linked_batch(review["review"] or {}, bean["linked_batch"], bean["grinder"], bean["grind_setting"])
    reference = None
    if bean["batch"] and bean["eligible"]:
        match = golden.match(connection, source, shot_id, preview=True)
        if match["status"] == "ready":
            reference = dict(match["reference"], similarity=match["comparison"]["similarity"])
    diagnostic = diagnostics.analyze(connection, source, shot_row["current_revision_id"])
    report = reports.analyze(connection, source, shot_row["current_revision_id"], target_dose)
    return {
        **dict(shot_row),
        "profile_display": display_name(shot_row["profile_title"]),
        "dose_matches_target": target_dose is not None and features["actual_dose_weight"] == target_dose,
        **insights.analyze(connection, source, shot_id, window, accepted_only),
        **review,
        "prediction": estimate,
        "bean": bean,
        "golden_match": reference,
        "diagnostics": diagnostic,
        "report": report,
        "checkup": reports.checkup(report, diagnostic, assessment, features),
        "session": sessions.detail(connection, source, shot_id, review["review"] or {}),
        "advice": advice.suggest(connection, shot, setup, features["actual_yield"], estimate["status"], samples),
        "history": reviews.events(connection, source, shot_id),
        "features": features,
        "assessment": assessment,
        "curve": curve,
        "curve_skipped": skipped,
        "shot": {key: shot.get(key) for key in ("workflow", "annotations", "stopReason")},
    }


def get_source_shot_features(
    connection: sqlite3.Connection,
    source_instance: str,
    shot_id: str,
    *,
    include_deleted: bool = False,
    now: str | None = None,
) -> dict[str, Any]:
    shot_row, revision_row = _require_current_shot(
        connection, source_instance, shot_id, include_deleted
    )
    features = features_for_revision(
        connection, source_instance, shot_id, revision_row, now=now
    )
    return {
        "source_instance": shot_row["source_instance"],
        "source_shot_id": shot_row["source_shot_id"],
        "current_revision_id": shot_row["current_revision_id"],
        "canonical_hash": revision_row["canonical_hash"],
        "feature_input_hash": revision_row["feature_input_hash"],
        "fetched_at": revision_row["fetched_at"],
        "soft_deleted_at": shot_row["soft_deleted_at"],
        "features": features,
    }


def get_source_shot_assessment(
    connection: sqlite3.Connection,
    source_instance: str,
    shot_id: str,
    *,
    include_deleted: bool = False,
    now: str | None = None,
) -> dict[str, Any]:
    shot_row, revision_row = _require_current_shot(
        connection, source_instance, shot_id, include_deleted
    )
    features = features_for_revision(
        connection, source_instance, shot_id, revision_row, now=now
    )
    return {
        "source_instance": shot_row["source_instance"],
        "source_shot_id": shot_row["source_shot_id"],
        "current_revision_id": shot_row["current_revision_id"],
        "canonical_hash": revision_row["canonical_hash"],
        "feature_input_hash": revision_row["feature_input_hash"],
        "fetched_at": revision_row["fetched_at"],
        "soft_deleted_at": shot_row["soft_deleted_at"],
        "assessment": evaluate(features),
    }


def iter_analysis_rows(
    connection: sqlite3.Connection,
    source_instance: str,
    *,
    include_deleted: bool = False,
    now: str | None = None,
) -> list[dict[str, Any]]:
    where = "s.source_instance = ?"
    parameters: list[Any] = [source_instance]
    if not include_deleted:
        where += " AND s.soft_deleted_at IS NULL"
    rows = connection.execute(
        f"""
        SELECT s.*, r.canonical_hash, r.feature_input_hash, r.fetched_at
        FROM current_reviews s
        JOIN source_shot_revisions r ON r.id = s.current_revision_id
        WHERE {where}
        ORDER BY CASE WHEN s.shot_timestamp_utc IS NULL THEN 1 ELSE 0 END,
                 s.shot_timestamp_utc DESC,
                 s.source_shot_id ASC
        """,
        parameters,
    ).fetchall()
    results: list[dict[str, Any]] = []
    for row in rows:
        revision = get_revision_by_id(connection, row["current_revision_id"])
        if revision is None:
            continue
        features = features_for_revision(
            connection, source_instance, row["source_shot_id"], revision, now=now
        )
        assessment = evaluate(features)
        results.append(
            {
                "source_instance": row["source_instance"],
                "source_shot_id": row["source_shot_id"],
                "current_revision_id": row["current_revision_id"],
                "canonical_hash": row["canonical_hash"],
                "feature_input_hash": row["feature_input_hash"],
                "fetched_at": row["fetched_at"],
                "shot_timestamp": row["shot_timestamp"],
                "shot_timestamp_utc": row["shot_timestamp_utc"],
                "profile_title": row["profile_title"],
                "first_seen_at": row["first_seen_at"],
                "last_seen_at": row["last_seen_at"],
                "soft_deleted_at": row["soft_deleted_at"],
                "deleted": row["soft_deleted_at"] is not None,
                "features": features,
                "assessment": assessment,
                "local_review": reviews.from_row(row),
            }
        )
    return results
