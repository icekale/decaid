from __future__ import annotations

import logging

import pytest

from quality_lab import store
from quality_lab.client import DecaidClient
from quality_lab.sync import SyncFatalError, perform_sync

from conftest import make_shot

SOURCE = "decaid-test"


def _client(fake_decaid, token=None):
    return DecaidClient(fake_decaid.url, token=token, max_retries=0, backoff_seconds=0)


def _sync(db, fake_decaid, token=None):
    return perform_sync(db, _client(fake_decaid, token), SOURCE)


def _revision_count(db, shot_id):
    return db.execute(
        "SELECT COUNT(*) FROM source_shot_revisions WHERE source_shot_id = ?", (shot_id,)
    ).fetchone()[0]


def _feature_count(db):
    return db.execute("SELECT COUNT(*) FROM shot_features").fetchone()[0]


def test_first_sync_creates_revisions_and_features(db, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    fake_decaid.shots["b"] = make_shot("b", timestamp="2026-01-16T08:00:00Z")
    summary = _sync(db, fake_decaid)
    assert summary["status"] == "ok"
    assert summary["created"] == 2
    assert summary["revision_created"] == 2
    assert summary["feature_computed"] == 2
    assert _feature_count(db) == 2
    state = store.get_sync_state(db, SOURCE)
    assert state["status"] == "ok"
    assert state["last_success_at"] is not None


def test_repeat_sync_is_idempotent(db, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    _sync(db, fake_decaid)
    before = db.execute("SELECT * FROM source_shot_revisions").fetchall()
    summary = _sync(db, fake_decaid)
    assert summary["unchanged"] == 1
    assert summary["revision_created"] == 0
    assert summary["feature_computed"] == 0
    assert summary["feature_reused"] == 1
    assert [tuple(row) for row in db.execute("SELECT * FROM source_shot_revisions")] == [
        tuple(row) for row in before
    ]


def test_annotation_only_change_creates_revision_but_reuses_features(db, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    _sync(db, fake_decaid)
    fake_decaid.shots["a"] = make_shot("a", annotations={"actualYield": 38.0})
    summary = _sync(db, fake_decaid)
    assert summary["updated"] == 1
    assert summary["revision_created"] == 1
    assert summary["feature_computed"] == 0
    assert summary["feature_reused"] == 1
    assert _revision_count(db, "a") == 2
    assert _feature_count(db) == 1
    features = store.get_source_shot_features(db, SOURCE, "a")["features"]
    assert features["actual_yield"] == 38.0


def test_measurement_change_creates_new_revision_and_keeps_old(db, fake_decaid):
    original = make_shot("a")
    fake_decaid.shots["a"] = original
    _sync(db, fake_decaid)
    measurements = make_shot("a")["measurements"]
    measurements[0]["machine"]["flow"] = 4.0
    fake_decaid.shots["a"] = make_shot("a", measurements=measurements)
    summary = _sync(db, fake_decaid)
    assert summary["updated"] == 1
    assert summary["feature_computed"] == 1
    assert _revision_count(db, "a") == 2
    assert _feature_count(db) == 2

    detail = store.get_source_shot_detail(db, SOURCE, "a")
    assert detail["revision_count"] == 2
    assert detail["shot"]["measurements"][0]["machine"]["flow"] == 4.0
    first = store.get_revision_by_id(db, detail["revisions"][0]["id"])
    assert '"flow":2.0' in first["canonical_json"]


def test_profile_change_creates_new_revision(db, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    _sync(db, fake_decaid)
    profile = make_shot("a")["workflow"]["profile"]
    profile["steps"][0]["pressure"] = 6.0
    fake_decaid.shots["a"] = make_shot("a", profile=profile)
    summary = _sync(db, fake_decaid)
    assert summary["revision_created"] == 1
    assert summary["feature_computed"] == 1


def test_reverting_content_reuses_existing_revision(db, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    _sync(db, fake_decaid)
    fake_decaid.shots["a"] = make_shot("a", annotations={"actualYield": 40.0})
    _sync(db, fake_decaid)
    fake_decaid.shots["a"] = make_shot("a")
    summary = _sync(db, fake_decaid)
    assert summary["revision_created"] == 0
    assert summary["updated"] == 1
    assert _revision_count(db, "a") == 2


def test_revisions_and_labels_are_immutable(db, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    _sync(db, fake_decaid)
    import sqlite3

    with pytest.raises(sqlite3.DatabaseError):
        db.execute("UPDATE source_shot_revisions SET canonical_json = '{}'")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("DELETE FROM source_shot_revisions")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("UPDATE outcome_labels SET actual_yield = 1")


def test_disappeared_shot_is_soft_deleted_and_restored(db, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    fake_decaid.shots["b"] = make_shot("b")
    _sync(db, fake_decaid)
    removed = fake_decaid.shots.pop("b")
    summary = _sync(db, fake_decaid)
    assert summary["soft_deleted"] == 1
    total, items = store.list_source_shots(db, SOURCE, limit=10, offset=0)
    assert [item["source_shot_id"] for item in items] == ["a"]
    total_all, items_all = store.list_source_shots(
        db, SOURCE, limit=10, offset=0, include_deleted=True
    )
    assert total_all == 2
    assert _revision_count(db, "b") == 1
    with pytest.raises(KeyError):
        store.get_source_shot_features(db, SOURCE, "b")

    fake_decaid.shots["b"] = removed
    summary = _sync(db, fake_decaid)
    assert summary["restored"] == 1
    assert summary["revision_created"] == 0
    assert store.list_source_shots(db, SOURCE, limit=10, offset=0)[0] == 2


def test_listed_but_missing_shot_is_soft_deleted(db, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    _sync(db, fake_decaid)
    fake_decaid.ids = ["a"]
    del fake_decaid.shots["a"]
    summary = _sync(db, fake_decaid)
    assert summary["not_found"] == 1
    assert summary["soft_deleted"] == 1
    assert summary["status"] == "ok"


def test_bad_shot_does_not_abort_sync(db, fake_decaid):
    fake_decaid.shots["good"] = make_shot("good")
    fake_decaid.shots["bad-json"] = b'{"id": "bad-json", "measurements": [NaN]}'
    fake_decaid.shots["wrong-id"] = make_shot("other")
    fake_decaid.shots["dup-keys"] = b'{"id": "dup-keys", "id": "dup-keys"}'
    fake_decaid.shot_overrides["server-error"] = (500, b'{"error":"boom"}')
    fake_decaid.ids = ["good", "bad-json", "wrong-id", "dup-keys", "server-error", "good"]
    summary = _sync(db, fake_decaid)
    assert summary["status"] == "partial"
    assert summary["created"] == 1
    assert summary["duplicate_ids"] == 1
    assert summary["error_count"] == 4
    assert {error["shot_id"] for error in summary["errors"]} == {
        "bad-json",
        "wrong-id",
        "dup-keys",
        "server-error",
    }
    state = store.get_sync_state(db, SOURCE)
    assert state["status"] == "partial"
    assert state["last_success_at"] is None


def test_failed_fetch_keeps_existing_shot_active(db, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    _sync(db, fake_decaid)
    fake_decaid.shot_overrides["a"] = (500, b'{"error":"boom"}')
    summary = _sync(db, fake_decaid)
    assert summary["status"] == "partial"
    assert summary["soft_deleted"] == 0
    assert store.list_source_shots(db, SOURCE, limit=10, offset=0)[0] == 1


def test_listing_failure_is_fatal_and_changes_nothing(db, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    _sync(db, fake_decaid)
    first_success = store.get_sync_state(db, SOURCE)["last_success_at"]
    fake_decaid.list_override = (503, b'{"error":"down"}')
    with pytest.raises(SyncFatalError) as excinfo:
        _sync(db, fake_decaid)
    assert excinfo.value.summary["status"] == "failed"
    state = store.get_sync_state(db, SOURCE)
    assert state["status"] == "failed"
    assert state["last_success_at"] == first_success
    assert store.list_source_shots(db, SOURCE, limit=10, offset=0)[0] == 1


def test_sources_are_isolated(db, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    perform_sync(db, _client(fake_decaid), "source-one")
    fake_decaid.shots.clear()
    perform_sync(db, _client(fake_decaid), "source-two")
    assert store.list_source_shots(db, "source-one", limit=10, offset=0)[0] == 1


def test_failed_shot_rolls_back_revision_and_counters(db, fake_decaid):
    db.execute("""
        CREATE TRIGGER reject_bad BEFORE INSERT ON shot_features
        WHEN NEW.source_shot_id = 'bad' BEGIN SELECT RAISE(ABORT, 'simulated failure'); END
    """)
    fake_decaid.shots = {shot_id: make_shot(shot_id) for shot_id in ["good", "bad"]}
    summary = _sync(db, fake_decaid)
    assert summary["status"] == "partial"
    assert summary["revision_created"] == summary["feature_computed"] == 1
    assert store.get_shot_row(db, SOURCE, "bad") is None
    assert _revision_count(db, "bad") == 0
    assert _revision_count(db, "good") == 1


def test_token_is_never_persisted_or_logged(db, db_path, fake_decaid, caplog):
    token = "test-token-not-a-real-secret"
    fake_decaid.shots["a"] = make_shot("a")
    fake_decaid.shot_overrides["b"] = (500, b'{"error":"boom"}')
    fake_decaid.ids = ["a", "b"]
    with caplog.at_level(logging.DEBUG):
        _sync(db, fake_decaid, token=token)
    assert fake_decaid.auth_headers[0] == f"Bearer {token}"
    assert token not in caplog.text
    db.execute("PRAGMA wal_checkpoint(FULL)")
    for path in db_path.parent.iterdir():
        assert token.encode() not in path.read_bytes()
