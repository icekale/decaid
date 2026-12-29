from __future__ import annotations

import csv
import gzip
import io
import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

from quality_lab import cli, store
from quality_lab.client import DecaidClient
from quality_lab.config import ConfigError, load_config
from quality_lab.export import CSV_COLUMNS
from quality_lab.server import QualityLabHTTPServer
from quality_lab.sync import perform_sync

from conftest import make_shot

SOURCE = "decaid-test"


@pytest.fixture
def api(db_path, fake_decaid):
    connection = store.connect(db_path)
    store.init_db(connection)
    connection.close()
    config = load_config(
        environ={
            "QUALITY_LAB_SOURCE_ID": SOURCE,
            "QUALITY_LAB_DB": str(db_path),
            "DECAID_BASE_URL": fake_decaid.url,
        }
    )
    server = QualityLabHTTPServer(config, ("127.0.0.1", 0))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}", server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def _request(url, method="GET", headers=None):
    request = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None,
                                     headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, dict(exc.headers), exc.read()


def _json(url, method="GET"):
    status, headers, body = _request(url, method)
    return status, headers, json.loads(body)


def _seed(db_path, fake_decaid):
    fake_decaid.shots["a"] = make_shot("a", timestamp="2026-01-15T08:00:00Z")
    fake_decaid.shots["b"] = make_shot("b", timestamp="2026-01-16T08:00:00Z")
    fake_decaid.shots["c/d"] = make_shot("c/d", timestamp="2026-01-14T08:00:00Z")
    connection = store.connect(db_path)
    try:
        perform_sync(
            connection,
            DecaidClient(fake_decaid.url, max_retries=0, backoff_seconds=0),
            SOURCE,
        )
    finally:
        connection.close()


def test_static_assets_negotiate_gzip_and_revalidate_each_representation(api):
    base, _ = api
    url = base + "/ui/app.js"
    status, plain, script = _request(url)
    assert status == 200 and "Content-Encoding" not in plain
    assert plain["Cache-Control"] == "private, no-cache"
    assert plain["Vary"] == "Accept-Encoding"
    assert plain["ETag"]
    headers = {"Accept-Encoding": "br, GZip; q=0.8", "If-None-Match": plain["ETag"]}
    status, encoded, body = _request(url, headers=headers)
    assert status == 200 and encoded["Content-Encoding"] == "gzip"
    assert encoded["ETag"] != plain["ETag"]
    assert int(encoded["Content-Length"]) == len(body) < len(script)
    assert gzip.decompress(body) == script
    headers["If-None-Match"] = '"older", W/' + encoded["ETag"]
    status, cached, body = _request(url, headers=headers)
    assert (status, body) == (304, b"")
    for name in ("ETag", "Vary", "Cache-Control", "Content-Security-Policy"):
        assert cached[name] == encoded[name]
    status, headers, body = _request(url, headers={"Accept-Encoding": "*;q=1, gzip;q=0"})
    assert status == 200 and body == script and headers["ETag"] == plain["ETag"]
    assert _request(base + "/", headers={"If-None-Match": "*"})[0] == 304


def test_large_json_get_compression_keeps_api_uncacheable(api, db_path, fake_decaid):
    base, _ = api
    _seed(db_path, fake_decaid)
    url = base + "/api/v1/source-shots/a/review"
    original = _request(url)[2]
    options = {"Accept-Encoding": "gzip", "If-None-Match": "*"}
    status, headers, body = _request(url, headers=options)
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert "ETag" not in headers and headers["Vary"] == "Accept-Encoding"
    assert headers["Content-Encoding"] == "gzip" and gzip.decompress(body) == original
    assert len(body) < len(original)
    status, headers, body = _request(base + "/missing", headers=options)
    assert status == 404 and headers["Cache-Control"] == "no-store"
    assert "Content-Encoding" not in headers and json.loads(body)["error"]["code"] == "not_found"


def test_overview_reuses_gzip_within_snapshot_budget(api, db_path, fake_decaid, monkeypatch):
    base, server = api
    _seed(db_path, fake_decaid)
    url = base + "/api/v1/overview"
    options = {"Accept-Encoding": "gzip"}
    compress = gzip.compress
    calls = []

    def counted(data, **kwargs):
        calls.append(len(data))
        return compress(data, **kwargs)

    monkeypatch.setattr(gzip, "compress", counted)
    original = _request(url)[2]
    for _ in range(2):
        assert gzip.decompress(_request(url, headers=options)[2]) == original
    assert calls == [len(original)]
    server._target = (server.config.base_url, "other")
    assert _json(url)[2]["items"] == []
    server._target = (server.config.base_url, SOURCE)
    monkeypatch.setattr("quality_lab.server.MAX_OVERVIEW_BYTES", len(original))
    for _ in range(2):
        assert gzip.decompress(_request(url, headers=options)[2]) == original
    assert calls == [len(original)] * 3


def test_bind_uses_listening_address_without_reverse_dns(db_path, monkeypatch):
    def unexpected_lookup(host):
        pytest.fail(f"unexpected reverse lookup for {host}")

    monkeypatch.setattr(socket, "getfqdn", unexpected_lookup)
    config = load_config(environ={}, db_path=db_path)
    with QualityLabHTTPServer(config, ("0.0.0.0", 0)) as server:
        assert server.server_name == "0.0.0.0"
        assert server.server_port == server.server_address[1] != 0


def test_health(api):
    base, _ = api
    status, headers, body = _json(f"{base}/health")
    assert status == 200
    assert headers["Content-Type"].startswith("application/json")
    assert body["status"] == "ok"
    assert body["source_instance"] == SOURCE
    assert body["database_schema_version"] == store.SCHEMA_VERSION
    assert body["last_sync"] is None


def test_list_shots_paginates_and_orders(api, db_path, fake_decaid):
    base, _ = api
    _seed(db_path, fake_decaid)
    status, _, body = _json(f"{base}/api/v1/source-shots?limit=2&offset=0")
    assert status == 200
    assert body["total"] == 3
    assert [item["source_shot_id"] for item in body["items"]] == ["b", "a"]
    _, _, page2 = _json(f"{base}/api/v1/source-shots?limit=2&offset=2")
    assert [item["source_shot_id"] for item in page2["items"]] == ["c/d"]


@pytest.mark.parametrize(
    "query",
    ["limit=0", "limit=1000", "limit=abc", "offset=-1", "include_deleted=maybe"],
)
def test_list_shots_rejects_bad_parameters(api, query):
    base, _ = api
    status, _, body = _json(f"{base}/api/v1/source-shots?{query}")
    assert status == 400
    assert body["error"]["code"] == "invalid_parameter"
    assert body["error"]["message"]


def test_shot_detail_features_assessment(api, db_path, fake_decaid):
    base, _ = api
    _seed(db_path, fake_decaid)
    status, _, detail = _json(f"{base}/api/v1/source-shots/c%2Fd")
    assert status == 200
    assert detail["source_shot_id"] == "c/d"
    assert detail["shot"]["id"] == "c/d"
    assert detail["revision_count"] == 1

    status, _, features = _json(f"{base}/api/v1/source-shots/a/features")
    assert status == 200
    assert features["features"]["frame_count"] == 3
    assert features["features"]["yield_source"] == "annotations.actualYield"
    assert features["features"]["estimated_volume"]["is_yield"] is False

    status, _, assessment = _json(f"{base}/api/v1/source-shots/a/assessment")
    assert status == 200
    consistency = assessment["assessment"]["process_consistency"]
    assert consistency["is_extraction_quality"] is False
    assert "disclaimer" in consistency


def test_unknown_shot_and_route_errors(api):
    base, _ = api
    status, _, body = _json(f"{base}/api/v1/source-shots/missing")
    assert status == 404
    assert body["error"]["code"] == "shot_not_found"
    status, _, body = _json(f"{base}/api/v1/nope")
    assert status == 404
    assert body["error"]["code"] == "not_found"


def test_method_errors(api):
    base, _ = api
    status, headers, body = _json(f"{base}/api/v1/sync")
    assert status == 405
    assert headers["Allow"] == "POST"
    status, _, body = _json(f"{base}/health", method="POST")
    assert status == 405
    status, _, body = _json(f"{base}/api/v1/source-shots/a", method="DELETE")
    assert status == 405
    assert body["error"]["code"] == "method_not_allowed"


def test_post_sync_reads_decaid_and_writes_local_only(api, fake_decaid):
    base, _ = api
    fake_decaid.shots["a"] = make_shot("a")
    status, _, summary = _json(f"{base}/api/v1/sync", method="POST")
    assert status == 200
    assert summary["status"] == "ok"
    assert summary["created"] == 1
    assert {request["method"] for request in fake_decaid.requests} == {"GET"}
    _, _, health = _json(f"{base}/health")
    assert health["last_sync"]["status"] == "ok"


def test_post_sync_reports_source_failure(api, fake_decaid):
    base, _ = api
    fake_decaid.list_override = (503, b'{"error":"down"}')
    status, _, body = _json(f"{base}/api/v1/sync", method="POST")
    assert status == 502
    assert body["error"]["code"] == "source_unavailable"
    assert body["error"]["details"]["sync"]["status"] == "failed"


def test_http_and_cli_reject_concurrent_sync_before_fetch(api, db, db_path, fake_decaid, monkeypatch):
    base, _ = api
    monkeypatch.setenv("QUALITY_LAB_DB", str(db_path))
    db.execute("BEGIN IMMEDIATE")
    try:
        assert _json(f"{base}/health")[0] == 200
        status, _, body = _json(f"{base}/api/v1/sync", method="POST")
        assert status == 409
        assert body["error"]["code"] == "sync_in_progress"
        assert cli.main(["sync", "--base-url", fake_decaid.url]) == 1
        assert not fake_decaid.requests
    finally:
        db.rollback()
    assert _json(f"{base}/api/v1/sync", method="POST")[0] == 200


def test_optional_periodic_sync_recovers_after_error_and_stops_on_close(db, db_path, fake_decaid):
    config = load_config(environ={
        "DECAID_BASE_URL": fake_decaid.url,
        "QUALITY_LAB_DB": str(db_path),
        "QUALITY_LAB_SYNC_INTERVAL_SECONDS": "1",
    })
    fake_decaid.list_override = [(401, b'{}'), None]
    fake_decaid.shots["a"] = make_shot("a")
    with QualityLabHTTPServer(config, ("127.0.0.1", 0)) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            deadline = time.monotonic() + 4
            while not store.get_shot_row(db, config.source_id, "a") and time.monotonic() < deadline:
                time.sleep(0.05)
            assert store.get_shot_row(db, config.source_id, "a")
            assert all(request["method"] == "GET" for request in fake_decaid.requests)
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert not thread.is_alive()


def test_missing_timezone_data_reports_installation_hint():
    with pytest.raises(ConfigError, match='tzdata'):
        load_config({'QUALITY_LAB_TIMEZONE': 'Missing/Timezone'})


def test_sync_interval_defaults_off_and_rejects_invalid_values():
    assert load_config({}).sync_interval_seconds == 0
    for invalid in ("bad", "-1", "2.5"):
        with pytest.raises(ConfigError):
            load_config({"QUALITY_LAB_SYNC_INTERVAL_SECONDS": invalid})


def test_post_sync_without_base_url(db_path):
    connection = store.connect(db_path)
    store.init_db(connection)
    connection.close()
    config = load_config(environ={"QUALITY_LAB_DB": str(db_path)})
    server = QualityLabHTTPServer(config, ("127.0.0.1", 0))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        status, _, body = _json(f"http://{host}:{port}/api/v1/sync", method="POST")
    finally:
        server.shutdown()
        server.server_close()
    assert status == 400
    assert body["error"]["code"] == "sync_not_configured"


def test_export_json(api, db_path, fake_decaid):
    base, _ = api
    _seed(db_path, fake_decaid)
    status, headers, body = _request(f"{base}/api/v1/export?format=json")
    assert status == 200
    assert headers["Content-Type"].startswith("application/json")
    assert "attachment" in headers["Content-Disposition"]
    payload = json.loads(body)
    assert payload["record_count"] == 3
    record = payload["records"][0]
    assert record["features"]["estimated_volume"]["estimated"] is True
    assert "assessment" in record


def test_export_csv(api, db_path, fake_decaid):
    base, _ = api
    _seed(db_path, fake_decaid)
    status, headers, body = _request(f"{base}/api/v1/export?format=csv")
    assert status == 200
    assert headers["Content-Type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(body.decode("utf-8"))))
    assert len(rows) == 3
    assert list(rows[0].keys()) == CSV_COLUMNS
    assert rows[0]["source_shot_id"] == "b"
    assert rows[0]["pouring_seconds"] == "1.0"
    assert rows[0]["extractor_version"] and rows[0]["rule_version"]


def test_cli_export_preserves_database(monkeypatch, db_path, db):
    monkeypatch.setenv("QUALITY_LAB_DB", str(db_path))
    assert cli.main(["export", "--format", "json", "--output", str(db_path)]) == 2
    assert db_path.read_bytes().startswith(b"SQLite format 3")


def test_sorting_respects_fractional_seconds_with_offsets(api, fake_decaid):
    base, _ = api
    fake_decaid.shots["a"] = make_shot("a", timestamp="2026-01-15T08:00:00Z")
    fake_decaid.shots["b"] = make_shot("b", timestamp="2026-01-15T09:00:00.500+01:00")
    _json(f"{base}/api/v1/sync", method="POST")
    _, _, page = _json(f"{base}/api/v1/source-shots")
    assert [row["source_shot_id"] for row in page["items"]] == ["b", "a"]


def test_export_rejects_unknown_format(api):
    base, _ = api
    status, _, body = _json(f"{base}/api/v1/export?format=xml")
    assert status == 400
    assert body["error"]["code"] == "invalid_parameter"


def test_cli_rejects_token_argument():
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["sync", "--base-url", "http://127.0.0.1:1", "--token", "x"])
    assert excinfo.value.code == 2


def test_cli_sync_and_export(monkeypatch, tmp_path, fake_decaid, capsys):
    db_path = tmp_path / "cli.sqlite3"
    monkeypatch.setenv("QUALITY_LAB_DB", str(db_path))
    monkeypatch.setenv("QUALITY_LAB_SOURCE_ID", SOURCE)
    monkeypatch.setenv("DECAID_API_TOKEN", "test-token-not-a-real-secret")
    monkeypatch.delenv("DECAID_BASE_URL", raising=False)
    fake_decaid.shots["a"] = make_shot("a")

    assert cli.main(["sync", "--base-url", fake_decaid.url]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["created"] == 1
    assert "test-token-not-a-real-secret" not in out.out + out.err
    assert fake_decaid.auth_headers[0] == "Bearer test-token-not-a-real-secret"

    output = tmp_path / "exports" / "shots.csv"
    assert cli.main(["export", "--format", "csv", "--output", str(output)]) == 0
    assert output.read_text(encoding="utf-8").splitlines()[0].split(",") == CSV_COLUMNS

    assert cli.main(["export", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["record_count"] == 1


def test_cli_sync_requires_base_url(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("QUALITY_LAB_DB", str(tmp_path / "cli.sqlite3"))
    monkeypatch.delenv("DECAID_BASE_URL", raising=False)
    assert cli.main(["sync"]) == 2
    assert "base URL is required" in capsys.readouterr().err


def test_cli_sync_fatal_exit_code(monkeypatch, tmp_path, fake_decaid, capsys):
    monkeypatch.setenv("QUALITY_LAB_DB", str(tmp_path / "cli.sqlite3"))
    fake_decaid.list_override = (401, b'{"error":"unauthorized"}')
    assert cli.main(["sync", "--base-url", fake_decaid.url]) == 1
    assert json.loads(capsys.readouterr().err)["status"] == "failed"


def test_csv_neutralizes_spreadsheet_formulas(db, fake_decaid):
    from quality_lab.export import render_export

    profile = make_shot()["workflow"]["profile"]
    profile["title"] = "=HYPERLINK(\"http://example.invalid\")"
    fake_decaid.shots["a"] = make_shot("a", profile=profile)
    perform_sync(db, DecaidClient(fake_decaid.url, max_retries=0, backoff_seconds=0), SOURCE)
    content, _ = render_export(db, SOURCE, "csv")
    row = next(csv.DictReader(io.StringIO(content)))
    assert row["profile_title"].startswith("'=")
    assert row["flow_mean"] == "2.0"
