from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from quality_lab.client import DecaidClient
from quality_lab.discovery import _probe, discover, parse_subnets, source_instance_for_url
from quality_lab.server import QualityLabHTTPServer
from quality_lab.config import load_config


class IdentityServer:
    def __init__(self, *, valid: bool = True):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path == "/api/v1/manifest":
                    payload = {"api": "v1", "docs": {"port": 4001}} if valid else {"api": "other"}
                elif self.path == "/api/v1/info":
                    payload = {"version": "1.0", "fullVersion": "1.0.0", "localIp": "192.168.5.10"}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self):
        return self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def test_discovery_accepts_only_validated_decaid(monkeypatch):
    valid = IdentityServer()
    invalid = IdentityServer(valid=False)
    try:
        assert _probe("127.0.0.1", valid.port, 1) is not None
        assert _probe("127.0.0.1", invalid.port, 1) is None
    finally:
        valid.close()
        invalid.close()


def test_discovery_zero_and_multiple(monkeypatch):
    monkeypatch.setattr("quality_lab.discovery._probe", lambda host, port, timeout: None)
    assert discover(parse_subnets("192.168.5.0/30"), port=8080).status == "none"
    from quality_lab.discovery import DiscoveryCandidate
    monkeypatch.setattr("quality_lab.discovery._probe", lambda host, port, timeout: DiscoveryCandidate(f"http://{host}:{port}", {}))
    result = discover(parse_subnets("192.168.5.0/30"), port=8080)
    assert result.status == "multiple"
    assert result.selected is None


def test_discovery_rejects_public_or_large_subnets():
    with pytest.raises(ValueError):
        parse_subnets("8.8.8.0/24")
    with pytest.raises(ValueError):
        parse_subnets("192.168.0.0/16")


def test_source_instance_is_stable_and_opaque():
    first = source_instance_for_url("decaid-local", "http://192.168.5.10:8080")
    assert first == source_instance_for_url("decaid-local", "http://192.168.5.10:8080")
    assert "192.168" not in first


def test_discovery_mode_server_reports_result_without_token(tmp_path, monkeypatch):
    config = load_config(environ={
        "QUALITY_LAB_DB": str(tmp_path / "lab.sqlite3"),
        "QUALITY_LAB_DISCOVERY_SUBNETS": "192.168.5.0/30",
        "DECAID_API_TOKEN": "should-not-be-sent",
    })
    from quality_lab.discovery import DiscoveryCandidate, DiscoveryResult
    selected = DiscoveryCandidate("http://192.168.5.2:8080", {"fullVersion": "x"})
    monkeypatch.setattr("quality_lab.server.discover", lambda *args, **kwargs: DiscoveryResult("selected", "now", (selected,), selected))
    server = QualityLabHTTPServer(config, ("127.0.0.1", 0))
    try:
        result = server.ensure_discovered()
        assert result.selected.url == selected.url
        assert server.active_source_id.startswith("decaid-local-")
    finally:
        server.server_close()


@pytest.mark.parametrize("catalog_only", [False, True])
def test_server_restores_unique_discovered_source_id(tmp_path, catalog_only):
    from quality_lab import store

    db_path = tmp_path / "lab.sqlite3"
    connection = store.connect(db_path)
    store.init_db(connection)
    if catalog_only:
        connection.execute("INSERT INTO source_catalog VALUES (?, ?, ?, ?)",
                           ("decaid-local-abc123", "beans", "b", '{"name":"test"}'))
    else:
        connection.execute(
            "INSERT INTO source_shots(source_instance, source_shot_id, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?)",
            ("decaid-local-abc123", "shot", "now", "now"),
        )
    connection.close()
    config = load_config(environ={
        "QUALITY_LAB_DB": str(db_path),
        "QUALITY_LAB_DISCOVERY_SUBNETS": "192.168.5.0/30",
    })
    server = QualityLabHTTPServer(config, ("127.0.0.1", 0))
    try:
        assert server.active_source_id == "decaid-local-abc123"
    finally:
        server.server_close()
