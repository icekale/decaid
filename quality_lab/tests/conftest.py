from __future__ import annotations

import hashlib
import json
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from quality_lab import store  # noqa: E402


class FakeDecaidServer:
    def __init__(self) -> None:
        self.shots: dict[str, object] = {}
        self.catalogs = {"beans": [], "bean-batches": [], "grinders": []}
        self.catalog_errors: dict[str, int] = {}
        self.dial_catalog = {}
        self.dial_validators: list[str | None] = []
        self.ids: list[str] | None = None
        self.list_override: object = None
        self.shot_overrides: dict[str, object] = {}
        self.requests: list[dict[str, str]] = []
        self.auth_headers: list[str | None] = []
        self.validators: list[str | None] = []
        self.recent_override: tuple[int, bytes] | None = None
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "FakeDecaid/1.0"

            def log_message(self, format: str, *args: object) -> None:
                return

            def _record(self, method: str) -> urllib.parse.SplitResult:
                parsed = urllib.parse.urlsplit(self.path)
                with outer._lock:
                    outer.requests.append(
                        {
                            "method": method,
                            "path": parsed.path,
                            "query": parsed.query,
                        }
                    )
                    outer.auth_headers.append(self.headers.get("Authorization"))
                return parsed

            def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _conditional(self, body: bytes, validator: str | None) -> None:
                etag = '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
                if validator == etag:
                    self._send(304, b"")
                    return
                self.send_response(200)
                self.send_header("ETag", etag)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                parsed = self._record("GET")
                kind = parsed.path.removeprefix("/api/v1/")
                if kind in outer.catalogs:
                    self._send(outer.catalog_errors.get(kind, 200), json.dumps(outer.catalogs[kind]).encode())
                    return
                if kind == "store/trace-pro-quality-lab-v1" and parsed.query == "full=1":
                    validator = self.headers.get("If-None-Match")
                    outer.dial_validators.append(validator)
                    if "dial" in outer.catalog_errors:
                        self._send(outer.catalog_errors["dial"], b'{}')
                        return
                    self._conditional(json.dumps(outer.dial_catalog).encode(), validator)
                    return
                if parsed.path == "/api/v1/shots":
                    validator = self.headers.get("If-None-Match")
                    outer.validators.append(validator)
                    if outer.recent_override:
                        self._send(*outer.recent_override)
                        return
                    limit = int(urllib.parse.parse_qs(parsed.query)["limit"][0])
                    shots = sorted(outer.shots.values(), key=lambda shot: shot["timestamp"], reverse=True)
                    items = [{k: v for k, v in shot.items() if k != "measurements"} for shot in shots[:limit]]
                    body = json.dumps({"items": items, "total": len(shots)}).encode()
                    self._conditional(body, validator)
                    return
                if parsed.path == "/api/v1/shots/ids":
                    override = outer._take_override("list")
                    if override is not None:
                        self._send(override[0], override[1])
                        return
                    with outer._lock:
                        ids = list(outer.shots.keys()) if outer.ids is None else list(outer.ids)
                    self._send(200, json.dumps(ids).encode("utf-8"))
                    return
                prefix = "/api/v1/shots/"
                if parsed.path.startswith(prefix):
                    shot_id = urllib.parse.unquote(parsed.path[len(prefix):])
                    override = outer._take_override(shot_id)
                    if override is not None:
                        self._send(override[0], override[1])
                        return
                    with outer._lock:
                        shot = outer.shots.get(shot_id)
                    if shot is None:
                        self._send(404, b'{"error":"Shot not found"}')
                        return
                    if isinstance(shot, (bytes, bytearray)):
                        body = bytes(shot)
                    else:
                        body = json.dumps(shot, ensure_ascii=False).encode("utf-8")
                    self._send(200, body)
                    return
                self._send(404, b'{"error":"Not found"}')

            def _reject_write(self) -> None:
                self._record(self.command)
                self._send(405, b'{"error":"method not allowed"}')

            do_POST = _reject_write
            do_PUT = _reject_write
            do_DELETE = _reject_write
            do_PATCH = _reject_write

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    def _take_override(self, key: str):
        with self._lock:
            if key == "list":
                current = self.list_override
                if isinstance(current, list):
                    if not current:
                        return None
                    item = current.pop(0)
                else:
                    item = current
                return None if item is None else item
            current = self.shot_overrides.get(key)
            if isinstance(current, list):
                if not current:
                    return None
                item = current.pop(0)
                return None if item is None else item
            return current

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


@pytest.fixture
def fake_decaid():
    server = FakeDecaidServer()
    try:
        yield server
    finally:
        server.close()


def make_shot(
    shot_id: str = "shot-1",
    *,
    timestamp: str = "2026-01-15T08:00:00.000+01:00",
    measurements: object = None,
    profile: object = None,
    context: object = None,
    annotations: object = "default",
    stop_reason: object = "targetWeight",
    extra: dict | None = None,
) -> dict:
    if measurements is None:
        measurements = [
            {
                "machine": {
                    "timestamp": "2026-01-15T09:00:00.000",
                    "state": {"state": "espresso", "substate": "pouring"},
                    "flow": 2.0,
                    "pressure": 9.0,
                    "targetFlow": 2.0,
                    "targetPressure": 9.0,
                    "mixTemperature": 90.0,
                    "groupTemperature": 92.0,
                    "profileFrame": 0,
                },
                "scale": {
                    "timestamp": "2026-01-15T09:00:00.000",
                    "weight": 10.0,
                    "weightFlow": 1.0,
                },
                "volume": 10.0,
            },
            {
                "machine": {
                    "timestamp": "2026-01-15T09:00:00.500",
                    "state": {"state": "espresso", "substate": "pouring"},
                    "flow": 2.0,
                    "pressure": 9.0,
                    "targetFlow": 2.0,
                    "targetPressure": 9.0,
                    "mixTemperature": 90.0,
                    "groupTemperature": 92.0,
                    "profileFrame": 0,
                },
                "scale": {
                    "timestamp": "2026-01-15T09:00:00.500",
                    "weight": 24.0,
                    "weightFlow": 2.0,
                },
                "volume": 25.0,
            },
            {
                "machine": {
                    "timestamp": "2026-01-15T09:00:01.000",
                    "state": {"state": "espresso", "substate": "pouring"},
                    "flow": 2.0,
                    "pressure": 9.0,
                    "targetFlow": 2.0,
                    "targetPressure": 9.0,
                    "mixTemperature": 90.0,
                    "groupTemperature": 92.0,
                    "profileFrame": 0,
                },
                "scale": {
                    "timestamp": "2026-01-15T09:00:01.000",
                    "weight": 36.0,
                    "weightFlow": 1.5,
                },
                "volume": 40.0,
            },
        ]
    if profile is None:
        profile = {
            "title": "Default Profile",
            "beverage_type": "espresso",
            "steps": [
                {
                    "name": "extraction",
                    "pump": "pressure",
                    "pressure": 9.0,
                    "flow": 2.0,
                    "transition": "fast",
                    "exit": {"type": "weight", "value": 36.0},
                    "volume": 40.0,
                    "seconds": 30.0,
                }
            ],
        }
    if context is None:
        context = {"targetDoseWeight": 18.0, "targetYield": 36.0}
    if annotations == "default":
        annotations = {"actualYield": 36.2}

    shot: dict = {
        "id": shot_id,
        "timestamp": timestamp,
        "createdAt": "2026-01-15T07:00:10.000Z",
        "updatedAt": "2026-01-15T07:00:20.000Z",
        "measurements": measurements,
        "workflow": {
            "id": "wf-1",
            "name": "Test Workflow",
            "profile": profile,
            "context": context,
        },
    }
    if stop_reason is not None:
        shot["stopReason"] = stop_reason
    if annotations is not None:
        shot["annotations"] = annotations
    if extra:
        shot.update(extra)
    return shot


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "quality_lab.sqlite3"


@pytest.fixture
def db(db_path: Path):
    connection = store.connect(db_path)
    store.init_db(connection)
    try:
        yield connection
    finally:
        connection.close()
