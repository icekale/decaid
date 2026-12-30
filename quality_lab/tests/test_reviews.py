from __future__ import annotations

import csv
import io
import json
import sqlite3
import urllib.error
import urllib.request
from contextlib import closing

import pytest

from conftest import make_shot
from quality_lab import store
from quality_lab.client import DecaidClient
from quality_lab.sync import SyncInProgress, perform_sync
from test_api_cli import SOURCE, _json, _request, api


@pytest.fixture
def shot_api(api, fake_decaid):
    base, _ = api
    fake_decaid.shots["a/b"] = make_shot(
        "a/b", context={"coffeeName": "耶加雪菲", "grinderSetting": "4.5"},
        annotations={"actualYield": 36, "enjoyment": 7, "espressoNotes": "<script>test</script>"},
    )
    assert _json(base + "/api/v1/sync", "POST")[2]["created"] == 1
    return base, base + "/api/v1/source-shots/a%2Fb/review"


def _post(url, payload, **headers):
    headers.setdefault("Content-Type", "application/json")
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    request = urllib.request.Request(url, data=raw, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def _edit(view, review):
    return {"source_instance": view["source_instance"], "base_revision_id": view["current_revision_id"],
            "expected_version": view["version"], "review": review}


def test_review_detail_save_conflict_export_clear_restore(shot_api, fake_decaid, db):
    base, url = shot_api
    status, _, view = _json(url)
    assert status == 200
    assert view["version"] == 0 and view["review"] is None
    assert view["curve"][1]["time"] == 0.5
    assert view["curve"][1]["target_pressure"] == 9
    assert view["curve"][1]["target_flow"] is None
    assert view["shot"]["annotations"]["enjoyment"] == 7
    labels = {"state": "accepted", "rating": 0, "repeat": False, "sweetness": 3,
              "flavors": ["citrus"], "observations": ["spray"], "issues": ["scale"],
              "tds": 9.1, "yield_g": 35.4, "note": "=SUM(1,2)"}
    payload = _edit(view, labels)
    assert _post(url, payload)[0] == 200
    assert _post(url, payload)[0] == 409
    view = _json(url)[2]
    assert view["review"] == labels and view["version"] == 1
    assert view["features"]["actual_yield"] == 36
    assert not any(r["method"] != "GET" for r in fake_decaid.requests)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM review_events")
    exported = _json(base + "/api/v1/export")[2]["records"][0]
    assert exported["local_review"]["review"] == labels
    assert exported["features"]["outcome"]["enjoyment"] == 7
    row = next(csv.DictReader(io.StringIO(_request(base + "/api/v1/export?format=csv")[2].decode())))
    assert row["local_note"].startswith("'=") and float(row["local_rating"]) == 0
    assert _post(url, _edit(view, None))[0] == 200
    view = _json(url)[2]
    assert view["review"] is None and view["version"] == 2 and view["state"] == "pending"
    assert _post(url, _edit(view, view["history"][-1]["review"]))[0] == 200
    view = _json(url)[2]
    assert view["version"] == 3 and view["review"] == labels


def test_single_review_rejects_pending_setup_without_losing_score_or_note(shot_api):
    _, url = shot_api
    labels = {"state": "accepted", "rating": 8, "note": "bright"}
    assert _post(url, _edit(_json(url)[2], labels))[0] == 200
    saved = _json(url)[2]
    code, error = _post(url, _edit(saved, {"state": "pending", "grinder": "K6"}))
    assert code == 400 and error["error"]["code"] == "invalid_review"
    current = _json(url)[2]
    assert current["state"] == "accepted" and current["review"] == labels
    assert current["history"] == saved["history"] and current["version"] == saved["version"]


def test_review_survives_resync_and_flags_telemetry_and_context(shot_api, fake_decaid):
    base, url = shot_api
    sync = base + "/api/v1/sync"
    shot = fake_decaid.shots["a/b"]
    first = {"state": "accepted", "rating": 8.5}
    assert _post(url, _edit(_json(url)[2], first))[0] == 200
    old = _json(url)[2]
    shot["annotations"]["enjoyment"] = 9
    _json(sync, "POST")
    view = _json(url)[2]
    assert view["state"] == "accepted" and view["review"] == first
    assert view["base_revision_id"] != view["current_revision_id"]
    assert _post(url, _edit(old, None))[0] == 409
    shot["workflow"]["context"]["coffeeName"] = "B"
    _json(sync, "POST")
    view = _json(url)[2]
    assert view["state"] == "stale" and view["context_changed"] and not view["telemetry_changed"]
    assert _post(url, _edit(view, first))[0] == 200
    shot["measurements"][0]["machine"]["pressure"] = 3
    _json(sync, "POST")
    assert _json(url)[2]["telemetry_changed"]
    assert _json(base + "/api/v1/history?state=stale")[2]["total"] == 1
    fake_decaid.shots.clear()
    result = _json(sync, "POST")[2]
    assert result["status"] == "partial" and result["held_deletions"] == 1
    assert _json(url)[2]["review"] == first
    assert _json(sync + "?confirm_deletions=" + result["deletion_token"], "POST")[2]["soft_deleted"] == 1
    assert _json(url)[0] == 404
    assert _json(url + "?include_deleted=true")[2]["review"] == first
    assert _post(url, _edit(view, first))[0] == 404
    fake_decaid.shots["a/b"] = shot
    _json(sync, "POST")
    assert _json(url)[2]["review"] == first


def test_history_filters_pagination_and_missing_frames(shot_api, fake_decaid):
    base, url = shot_api
    fake_decaid.shots["b"] = make_shot("b", timestamp="2026-02-10T00:00:00Z", measurements=[])
    _json(base + "/api/v1/sync", "POST")
    assert _post(url, _edit(_json(url)[2], {"state": "excluded", "rating": 6}))[0] == 200
    def history(query):
        return _json(base + "/api/v1/history?" + query)[2]
    page = history("limit=1")
    assert page["total"] == 2 and len(page["items"]) == 1
    assert history("state=pending")["items"][0]["source_shot_id"] == "b"
    assert history("q=4.5&state=excluded&until=2026-01-15")["total"] == 1
    assert history("since=2026-02-01&min_rating=1")["total"] == 0
    assert history("sort=oldest")["items"][0]["coffee"] == "耶加雪菲"
    assert history("q=%25")["total"] == 0
    assert history("min_rating=7")["total"] == 0
    assert _json(base + "/api/v1/history?sort=invalid")[0] == 400
    assert _json(base + "/api/v1/source-shots/b/review")[2]["curve"] == []


def test_browser_boundary_and_malformed_reviews(shot_api):
    base, url = shot_api
    status, headers, html = _request(base + "/")
    assert status == 200 and b"Quality Lab" in html
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert _request(base + "/ui/app.js")[0] == 200
    assert "萃取助手".encode() in html
    assert _request(base + "/ui/assistant.js")[0] == 200
    assert "AI 设置".encode() in html
    assert "满意度、复刻意愿和偏好".encode() in html
    assert _request(base + "/ui/coach.js")[0] == 200
    assert "磨豆机档案".encode() in html
    assert html.count(b'aria-controls="grinderPicker"') == 4
    assert _request(base + "/ui/grinders.js")[0] == 200
    assert _request(base + "/ui/findings.js")[0] == 200
    assert _request(base + "/ui/plot.js")[0] == 200
    assert _request(base + "/ui/../config.py")[0] == 404
    view = _json(url)[2]
    valid = _edit(view, {"state": "accepted"})
    for headers in ({"Origin": "https://foreign.invalid"}, {"Host": "malicious.invalid"},
                    {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}):
        assert _post(url, valid, **headers)[0] == 403
        assert _post(base + "/api/v1/sync", {}, **headers)[0] == 403
    assert _post(url, valid, **{"Content-Type": "text/plain"})[0] == 415
    assert _post(url, b"a" * 70000)[0] == 413
    for bad in ({}, {"state": "bad"}, {"rating": True}, {"rating": 11}, {"body": 0},
                {"issues": ["invalid"]}, {"note": "x" * 4001}, {"tds": 101}, {"repeat": 1}):
        payload = _edit(view, {"state": "accepted", **bad} if bad else {})
        assert _post(url, payload)[0] == 400
    assert _post(url, {**valid, "source_instance": "other"})[0] == 400
    assert _post(url, b'{"state":NaN}')[0] == 400
    assert _post(url, valid, Origin=base)[0] == 200


def test_sync_network_phase_allows_reviews_and_rejects_other_syncs(shot_api, db, db_path, fake_decaid):
    _, url = shot_api
    edit = _edit(_json(url)[2], {"state": "accepted", "note": "saved during download"})
    observed = []
    class Download(DecaidClient):
        def get_shot(self, shot_id):
            observed.append(_post(url, edit)[0])
            with closing(store.connect(db_path)) as other:
                with pytest.raises(SyncInProgress):
                    perform_sync(other, DecaidClient(fake_decaid.url), SOURCE)
            return super().get_shot(shot_id)
    assert perform_sync(db, Download(fake_decaid.url), SOURCE)["status"] == "ok"
    assert observed == [200]
    assert _json(url)[2]["review"] == edit["review"]


def test_v1_migration_retains_records_and_indexes_history(db_path, fake_decaid):
    with closing(store.connect(db_path)) as db:
        db.executescript(store.SCHEMA_SQL)
        db.execute("PRAGMA user_version = 1")
        shot = make_shot("old", context={"coffeeName": "Archived"})
        db.execute("INSERT INTO source_shots(source_instance,source_shot_id,first_seen_at,last_seen_at) VALUES ('archive','old','a','b')")
        revision = store.insert_revision(db, source_instance="archive", shot_id="old", canonical_json_text=json.dumps(shot),
                                         canonical_hash="old-hash", feature_input_hash="old-features", shot=shot, fetched_at="a")
        db.execute("UPDATE source_shots SET current_revision_id=?", (revision,))
        store.init_db(db)
        store.init_db(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        assert db.execute("SELECT coffee FROM shot_index").fetchone()[0] == "Archived"
        assert store.get_source_shot_detail(db, "archive", "old")["shot"] == shot
        fake_decaid.shots["old"] = shot
        perform_sync(db, DecaidClient(fake_decaid.url), "other")
        assert db.execute("SELECT count(*) FROM shot_index").fetchone()[0] == 2


def test_curve_gaps_scale_age_and_filtering(shot_api, fake_decaid):
    base, url = shot_api
    frames = fake_decaid.shots["a/b"]["measurements"]
    frames[0]["machine"]["pressure"] = 6
    frames[1]["scale"]["timestamp"] = "2026-01-15T08:58:00"
    frames[2]["machine"]["profileFrame"] = 20
    _json(base + "/api/v1/sync", "POST")
    view = _json(url)[2]
    assert view["curve"][1]["weight"] is None
    assert view["curve"][2]["target_pressure"] is None
    assert _json(base + "/api/v1/history?min_pressure=1")[2]["total"] == 1
    assert _json(base + "/api/v1/history?min_pressure=2")[2]["total"] == 0
    frames[0]["machine"]["timestamp"] += "Z"
    _json(base + "/api/v1/sync", "POST")
    view = _json(url)[2]
    assert not view["curve"] and "mixed_timestamp_offsets" in view["features"]["issues"]
    assert _json(base + "/api/v1/history?quality=incomplete")[2]["total"] == 1


def test_failed_review_writes_and_source_isolation(shot_api, db, fake_decaid):
    base, url = shot_api
    perform_sync(db, DecaidClient(fake_decaid.url), "second")
    payload = _edit(_json(url)[2], {"state": "accepted", "note": "new\r=1+1"})
    with db:
        db.execute("BEGIN IMMEDIATE")
        assert _post(url, payload)[1]["error"]["code"] == "database_busy"
    assert _post(url, payload)[0] == 200
    assert store.review_detail(db, "second", "a/b", False)["version"] == 0
    assert _json(base + "/api/v1/history")[2]["reviewed"] == 1
    data = _request(base + "/api/v1/export?format=csv")[2].decode()
    rows = list(csv.DictReader(io.StringIO(data, newline="")))
    assert len(rows) == 1 and rows[0]["local_note"] == "new\r=1+1"
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE review_events SET review_json = NULL")


def test_focus_and_continuation_follow_filtered_order_across_pages(shot_api, fake_decaid):
    base, url = shot_api
    for key in ("b", "c", "d"):
        fake_decaid.shots[key] = make_shot(key)
    _json(base + "/api/v1/sync", "POST")
    path = base + "/api/v1/history?limit=2&sort=rating"
    first = _json(path)[2]
    assert first["next_id"] == "c"
    assert _post(url, _edit(_json(url)[2], {"state": "accepted", "rating": 7}))[0] == 200
    last_url = base + "/api/v1/source-shots/d/review"
    assert _post(last_url, _edit(_json(last_url)[2], {"state": "accepted", "rating": 9}))[0] == 200
    page = _json(path + "&offset=2&focus=d")[2]
    assert page["offset"] == 0 and page["items"][0]["source_shot_id"] == "d"
    assert page["next_id"] == "b"
    page = _json(path + "&focus=c")[2]
    assert page["offset"] == 2 and page["next_id"] is None
    page = _json(path + "&state=pending&offset=0&focus=d")[2]
    assert [row["source_shot_id"] for row in page["items"]] == ["b", "c"]


def test_sync_staging_failure_is_recoverable(shot_api, monkeypatch, fake_decaid):
    base, url = shot_api
    fake_decaid.shots["a/b"]["annotations"]["enjoyment"] = 8
    old = _json(url)[2]

    def unavailable(**kwargs):
        raise OSError("temporary storage full")

    with monkeypatch.context() as patch:
        patch.setattr("quality_lab.sync.TemporaryFile", unavailable)
        status, _, body = _json(base + "/api/v1/sync", "POST")
        assert status == 503 and body["error"]["code"] == "storage_error"
    assert _json(url)[2] == old
    assert _json(base + "/api/v1/sync", "POST")[2]["updated"] == 1


def test_sync_holds_unexpected_mass_deletions_until_matching_confirmation(shot_api, fake_decaid):
    base, url = shot_api
    sync = base + "/api/v1/sync"
    for key in ("b", "c", "d", "e"):
        fake_decaid.shots[key] = make_shot(key)
    last = _json(sync, "POST")[2]["finished_at"]
    fake_decaid.ids = ["b"]
    held = _json(sync, "POST")[2]
    assert held["status"] == "partial" and held["held_deletions"] == 4
    assert _json(url)[0] == 200
    assert _json(base + "/health")[2]["last_sync"]["last_success_at"] == last
    fake_decaid.ids = ["c"]
    changed = _json(sync + "?confirm_deletions=" + held["deletion_token"], "POST")[2]
    assert changed["soft_deleted"] == 0 and changed["deletion_token"] != held["deletion_token"]
    fake_decaid.ids = None
    fake_decaid.shots = {"new-" + str(i): make_shot("new-" + str(i)) for i in range(6)}
    for _ in range(2):
        summary = _json(sync, "POST")[2]
        assert summary["held_deletions"] == 5 and summary["created"] == 0
    assert _json(url)[0] == 200
    fake_decaid.shots = {key: make_shot(key) for key in ("a/b", "b", "c", "d", "e")}
    assert _json(sync, "POST")[2]["status"] == "ok"
    assert _json(base + "/api/v1/history?state=pending")[2]["total"] == 5


def test_curve_preserves_valid_points_around_invalid_intervals(shot_api, fake_decaid):
    base, url = shot_api
    frames = fake_decaid.shots["a/b"]["measurements"]
    frames.insert(1, frames[0])
    frames.insert(3, {})
    frames.insert(4, frames[0])
    _json(base + "/api/v1/sync", "POST")
    result = _json(url)[2]
    assert [point["time"] for point in result["curve"]] == [0, 0.5, 1.0]
    assert [point["break_before"] for point in result["curve"]] == [False, False, True]
    assert result["curve_skipped"] == {"missing_or_invalid": 1, "non_increasing": 2}
    assert result["features"]["duration_seconds"] is None
    assert not result["assessment"]["flags"]["process_consistency_available"]


def test_duplicate_frames_keep_chart_continuous_but_reversals_break_it(shot_api, fake_decaid):
    base, url = shot_api
    frames = fake_decaid.shots["a/b"]["measurements"]
    frames.insert(2, frames[1])
    _json(base + "/api/v1/sync", "POST")
    result = _json(url)[2]
    assert result["curve_skipped"] == {"non_increasing": 1}
    assert not any(point["break_before"] for point in result["curve"])
    frames.insert(2, frames[0])
    _json(base + "/api/v1/sync", "POST")
    assert _json(url)[2]["curve"][-1]["break_before"]


def test_atomic_export_keeps_prior_file_on_failure(monkeypatch, db_path, tmp_path, db):
    from quality_lab import cli

    monkeypatch.setenv("QUALITY_LAB_DB", str(db_path))
    output = tmp_path / "exports" / "shots.csv"
    output.parent.mkdir()
    output.write_text("original")

    def fail(*args):
        raise OSError("simulated interrupted export")

    monkeypatch.setattr(cli.os, "replace", fail)
    assert cli.main(["export", "--format", "csv", "--output", str(output)]) == 1
    assert output.read_text() == "original"
    assert list(output.parent.iterdir()) == [output]


def test_remote_plain_http_token_has_explicit_transport_warning(caplog):
    DecaidClient("http://192.0.2.1:8080", token="fixture-only")
    assert "unencrypted" in caplog.text and "fixture-only" not in caplog.text
    caplog.clear()
    DecaidClient("http://127.0.0.1:8080", token="fixture-only")
    DecaidClient("https://example.invalid", token="fixture-only")
    DecaidClient("http://192.0.2.1:8080")
    assert not caplog.text
