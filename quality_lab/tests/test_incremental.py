from __future__ import annotations

import threading
import time
from contextlib import closing

import pytest

from quality_lab import reviews, store
from quality_lab.client import DecaidClient, DecaidClientError
from quality_lab.config import ConfigError, load_config
from quality_lab.discovery import DiscoveryCandidate, DiscoveryResult
from quality_lab.incremental import IncrementalSync
from quality_lab.server import QualityLabHTTPServer
from quality_lab.sync import SyncInProgress, perform_sync

from conftest import make_shot
from test_api_cli import _json

SOURCE = "decaid-test"
PAGE = "/api/v1/shots"
IDS = PAGE + "/ids"
DIAL = "/api/v1/store/trace-pro-quality-lab-v1"
CATALOGS = ["/api/v1/beans", "/api/v1/bean-batches", "/api/v1/grinders", DIAL]


def paths(server):
    return [request["path"] for request in server.requests]


def client(server):
    return DecaidClient(server.url, max_retries=0)


def test_idle_poll_burst_and_restart_only_fetch_missing_details(db, fake_decaid):
    fake_decaid.shots["old"] = make_shot("old")
    perform_sync(db, client(fake_decaid), SOURCE)
    previous = store.get_sync_state(db, SOURCE)
    fake_decaid.requests.clear()
    worker = IncrementalSync(client(fake_decaid), SOURCE)
    writes = db.total_changes
    assert worker.poll(db)["processed"] == 0
    assert worker.poll(db)["not_modified"]
    assert paths(fake_decaid) == [PAGE, IDS, *CATALOGS, PAGE, DIAL]
    assert fake_decaid.validators[0] is None and fake_decaid.validators[1]
    assert db.total_changes == writes
    fake_decaid.requests.clear()
    for i in range(7):
        fake_decaid.shots[str(i)] = make_shot(str(i), timestamp=f"2026-02-0{i+1}T12:00:00Z")
    assert worker.poll(db)["created"] == 7
    assert paths(fake_decaid) == [PAGE, IDS] + [PAGE + f"/{i}" for i in range(7)] + CATALOGS
    fake_decaid.requests.clear()
    assert IncrementalSync(client(fake_decaid), SOURCE).poll(db)["processed"] == 0
    assert paths(fake_decaid) == [PAGE, IDS, *CATALOGS]
    assert store.get_sync_state(db, SOURCE) == previous
    assert all(request["method"] == "GET" for request in fake_decaid.requests)


def test_recent_annotation_revision_keeps_review(db, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    worker = IncrementalSync(client(fake_decaid), SOURCE)
    worker.poll(db)
    row = store.get_shot_row(db, SOURCE, "a")
    reviews.save(db, SOURCE, "a", {"source_instance": SOURCE, "base_revision_id": row["current_revision_id"],
                                   "expected_version": 0, "review": {"state": "accepted", "rating": 8}})
    fake_decaid.shots["a"]["annotations"]["actualYield"] = 39
    fake_decaid.requests.clear()
    summary = worker.poll(db)
    assert summary["updated"] == summary["feature_reused"] == 1
    assert paths(fake_decaid) == [PAGE, IDS, PAGE + "/a", *CATALOGS]
    assert reviews.current(db, SOURCE, "a")["review"]["rating"] == 8
    assert worker.poll(db)["processed"] == 0


def test_periodic_id_check_recovers_equal_count_backfill_without_deletions(db, fake_decaid, monkeypatch):
    fake_decaid.shots = {str(i): make_shot(str(i)) for i in range(6)}
    worker = IncrementalSync(client(fake_decaid), SOURCE)
    worker.poll(db)
    del fake_decaid.shots["5"]
    fake_decaid.shots["old/import"] = make_shot("old/import", timestamp="2024-01-01T00:00:00Z")
    assert worker.poll(db)["not_modified"]
    monkeypatch.setattr(worker, "next_id_check", 0)
    assert worker.poll(db)["created"] == 1
    assert paths(fake_decaid)[-6:] == [IDS, PAGE + "/old%2Fimport", *CATALOGS]
    assert store.get_shot_row(db, SOURCE, "5")["soft_deleted_at"] is None
    assert perform_sync(db, client(fake_decaid), SOURCE)["soft_deleted"] == 1
    fake_decaid.shots["5"] = make_shot("5")
    assert worker.poll(db)["restored"] == 1


def test_partial_batch_and_outage_retry_without_new_etag(db, fake_decaid):
    fake_decaid.shots = {key: make_shot(key) for key in ("a", "b")}
    fake_decaid.shot_overrides["b"] = [(404, b'{}'), None]
    worker = IncrementalSync(client(fake_decaid), SOURCE)
    assert worker.poll(db)["status"] == "partial"
    fake_decaid.requests.clear()
    assert worker.poll(db)["created"] == 1
    assert paths(fake_decaid) == [PAGE, IDS, PAGE + "/b", *CATALOGS]
    fake_decaid.recent_override = (503, b'{}')
    with pytest.raises(DecaidClientError):
        worker.poll(db)
    fake_decaid.recent_override = None
    fake_decaid.requests.clear()
    assert worker.poll(db)["processed"] == 0
    assert paths(fake_decaid) == [PAGE, IDS, *CATALOGS]
    assert fake_decaid.validators[-1] is None


def test_malformed_page_and_failed_listing_cannot_skip_new_shots(db, fake_decaid):
    worker = IncrementalSync(client(fake_decaid), SOURCE)
    worker.poll(db)
    fake_decaid.shots["a"] = make_shot("a")
    fake_decaid.recent_override = (200, b'{"items":null}')
    with pytest.raises(DecaidClientError):
        worker.poll(db)
    fake_decaid.recent_override = None
    fake_decaid.list_override = (503, b'{}')
    with pytest.raises(DecaidClientError):
        worker.poll(db)
    fake_decaid.list_override = None
    assert worker.poll(db)["created"] == 1
    assert fake_decaid.validators[-1] is None


def test_discovery_outage_does_not_stop_worker(db, db_path, fake_decaid, monkeypatch):
    candidate = DiscoveryCandidate(fake_decaid.url, {})
    attempts = []

    def discover(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("network unavailable")
        return DiscoveryResult("selected", "now", (candidate,), candidate)

    monkeypatch.setattr("quality_lab.server.discover", discover)
    monkeypatch.setattr("quality_lab.server.REDISCOVERY_DELAY_SECONDS", 1)
    config = load_config({"QUALITY_LAB_DB": str(db_path), "QUALITY_LAB_INCREMENTAL_INTERVAL_SECONDS": "1",
                          "QUALITY_LAB_DISCOVERY_SUBNETS": "192.168.5.0/30"})
    fake_decaid.shots["a"] = make_shot("a")
    with QualityLabHTTPServer(config, ("127.0.0.1", 0)) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline and not store.get_shot_row(db, server.active_source_id, "a"):
                time.sleep(0.05)
            assert store.get_shot_row(db, server.active_source_id, "a")
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_incremental_uses_sync_lock_and_protects_held_history(db, db_path, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a")
    perform_sync(db, client(fake_decaid), SOURCE)
    fake_decaid.shots.clear()
    held = perform_sync(db, client(fake_decaid), SOURCE)
    fake_decaid.requests.clear()
    worker = IncrementalSync(client(fake_decaid), SOURCE)
    with closing(store.connect(db_path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(SyncInProgress):
            worker.poll(db)
        assert not fake_decaid.requests
    worker.poll(db)
    assert paths(fake_decaid) == [PAGE, IDS]
    assert worker.poll(db)["not_modified"]
    assert paths(fake_decaid) == [PAGE, IDS, PAGE]
    assert store.get_shot_row(db, SOURCE, "a")["soft_deleted_at"] is None
    assert store.get_sync_state(db, SOURCE)["summary"]["deletion_token"] == held["deletion_token"]
    fake_decaid.shots["b"] = make_shot("b")
    with pytest.raises(DecaidClientError):
        worker.poll(db)
    assert not store.get_shot_row(db, SOURCE, "b")


def test_live_worker_rediscovers_and_catches_up_anonymously(db, db_path, fake_decaid, monkeypatch):
    candidate = DiscoveryCandidate(fake_decaid.url, {})
    attempts = []

    def discover(*args, **kwargs):
        attempts.append(1)
        return DiscoveryResult("selected", "now", (candidate,), candidate)

    monkeypatch.setattr("quality_lab.server.discover", discover)
    monkeypatch.setattr("quality_lab.server.REDISCOVERY_DELAY_SECONDS", 1)
    config = load_config({"QUALITY_LAB_DB": str(db_path), "QUALITY_LAB_INCREMENTAL_INTERVAL_SECONDS": "1",
                          "QUALITY_LAB_DISCOVERY_SUBNETS": "192.168.5.0/30", "DECAID_API_TOKEN": "explicit-only"})
    fake_decaid.recent_override = (503, b'{}')
    with QualityLabHTTPServer(config, ("127.0.0.1", 0)) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            base = "http://127.0.0.1:" + str(server.server_port)
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                health = _json(base + "/health")[2]
                status = health["incremental_sync"]
                if status["status"] == "failed":
                    fake_decaid.shots["new"] = make_shot("new")
                    fake_decaid.recent_override = None
                if status.get("changed_at"):
                    break
                time.sleep(0.05)
            assert status["status"] == "ok" and status["interval_seconds"] == 1
            assert status["changed_at"] and len(attempts) >= 2
            assert _json(base + "/api/v1/history")[2]["total"] == 1
            assert _json(base + "/api/v1/sync", "POST")[2]["unchanged"] == 1
            assert not any(fake_decaid.auth_headers)
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert not thread.is_alive()


def test_auto_sync_is_opt_in_and_rejects_invalid_intervals():
    assert load_config({}).incremental_interval_seconds == 0
    for value in ("-1", "0.5", "NaN", "2147483648"):
        with pytest.raises(ConfigError):
            load_config({"QUALITY_LAB_INCREMENTAL_INTERVAL_SECONDS": value})
