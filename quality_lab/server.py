from __future__ import annotations

import gzip
import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
import urllib.parse
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from typing import Any

from . import (__version__, batches, beans, coach, diagnostics, experiments, golden, grinders, learning, llm, notify,
               overview, reviews, sessions, similar)
from .canonical import strict_json_loads

from .client import DecaidClient, DecaidClientError
from .config import Config
from .discovery import DiscoveryResult, discover, parse_subnets, source_instance_for_url
from .export import render_export
from .incremental import IncrementalSync
from .store import (
    SCHEMA_VERSION,
    connect,
    get_source_shot_assessment,
    get_source_shot_detail,
    get_source_shot_features,
    get_sync_state,
    list_source_shots,
    review_detail,
)
from .sync import SyncFatalError, SyncInProgress, perform_sync
from .time_utils import utc_now_iso

LOGGER = logging.getLogger("quality_lab.server")
REDISCOVERY_DELAY_SECONDS = 60
NOTIFY_INTERVAL_SECONDS = 5
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_OVERVIEW_BYTES = 8 * 1024 * 1024
JSON_TYPE = "application/json; charset=utf-8"
UI = Path(__file__).with_name("ui")
ASSETS = {
    "/": ("index.html", "text/html"),
    "/ui/style.css": ("style.css", "text/css"),
    "/ui/app.js": ("app.js", "text/javascript"),
    "/ui/report.js": ("report.js", "text/javascript"),
    "/ui/coach.js": ("coach.js", "text/javascript"),
    "/ui/lab.js": ("lab.js", "text/javascript"),
    "/ui/grinders.js": ("grinders.js", "text/javascript"),
    "/ui/catalog.js": ("catalog.js", "text/javascript"),
    "/ui/overview.js": ("overview.js", "text/javascript"),
    "/ui/workspace.js": ("workspace.js", "text/javascript"),
    "/ui/sessions.js": ("sessions.js", "text/javascript"),
    "/ui/feedback.js": ("feedback.js", "text/javascript"),
    "/ui/trials.js": ("trials.js", "text/javascript"),
    "/ui/organize.js": ("organize.js", "text/javascript"),
    "/ui/dashboard.js": ("dashboard.js", "text/javascript"),
    "/ui/workspace.css": ("workspace.css", "text/css"),
    "/ui/assistant.js": ("assistant.js", "text/javascript"),
    "/ui/findings.js": ("findings.js", "text/javascript"),
    "/ui/chart.js": ("chart.js", "text/javascript"),
    "/ui/plot.js": ("plot.js", "text/javascript"),
    "/ui/stats.js": ("stats.js", "text/javascript"),
    "/ui/learning.js": ("learning.js", "text/javascript"),
    "/ui/deeplink.js": ("deeplink.js", "text/javascript"),
}


@dataclass
class _OverviewSnapshot:
    key: tuple[str, str, str, int]
    body: bytes
    compressed: bytes | None = None


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _asset(path: Path, _mtime_ns: int, compressed: bool) -> tuple[bytes, str]:
    body = path.read_bytes()
    if compressed:
        body = gzip.compress(body, compresslevel=6, mtime=0)
    return body, f'"{hashlib.sha256(body).hexdigest()}"'


def _restore_source_id(config: Config) -> str:
    if str(config.db_path) == ":memory:":
        return config.source_id
    try:
        with closing(connect(config.db_path, config.timezone)) as connection:
            rows = connection.execute(
                "SELECT source_instance FROM source_shots "
                "UNION SELECT source_instance FROM source_catalog ORDER BY source_instance"
            ).fetchall()
    except sqlite3.Error:
        return config.source_id
    values = [str(row[0]) for row in rows if row[0]]
    return values[0] if len(values) == 1 else config.source_id


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers or {}


def _query_value(query: dict[str, list[str]], name: str) -> str | None:
    values = query.get(name)
    if not values:
        return None
    return values[0]


def _parse_bool(query: dict[str, list[str]], name: str, default: bool = False) -> bool:
    raw = _query_value(query, name)
    if raw is None:
        return default
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    raise ApiError(
        400,
        "invalid_parameter",
        f"query parameter {name} must be a boolean (1/0/true/false)",
    )


def _parse_int(
    query: dict[str, list[str]],
    name: str,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    raw = _query_value(query, name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ApiError(
            400, "invalid_parameter", f"query parameter {name} must be an integer"
        ) from None
    if value < minimum or value > maximum:
        raise ApiError(
            400,
            "invalid_parameter",
            f"query parameter {name} must be between {minimum} and {maximum}",
        )
    return value


class QualityLabHandler(BaseHTTPRequestHandler):
    server_version = "QualityLab/" + __version__

    @property
    def config(self) -> Config:
        return self.server.config  # type: ignore[attr-defined]

    @property
    def source_id(self) -> str:
        return self.server.active_source_id  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    def do_OPTIONS(self) -> None:
        self._dispatch("OPTIONS")

    def _dispatch(self, method: str) -> None:
        try:
            self._check_origin(method)
            parsed = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            if method == "GET":
                self._handle_get(parsed.path, query)
            elif method == "POST":
                self._handle_post(parsed.path, query)
            else:
                raise ApiError(
                    405,
                    "method_not_allowed",
                    f"HTTP method {method} is not supported",
                    headers={"Allow": "GET, POST"},
                )
        except ApiError as exc:
            self._send_api_error(
                exc.status,
                exc.code,
                exc.message,
                details=exc.details,
                headers=exc.headers,
            )
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            LOGGER.exception("unhandled request error")
            try:
                self._send_api_error(500, "internal_error", "unexpected server error")
            except Exception:
                return

    def _check_origin(self, method: str) -> None:
        host = self.headers.get("Host", "").lower()
        if len(self.headers.get_all("Host", [])) != 1 or not re.fullmatch(
            r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?", host
        ):
            raise ApiError(403, "invalid_host", "use localhost or a loopback address")
        if method == "POST":
            origins = self.headers.get_all("Origin", [])
            site = self.headers.get("Sec-Fetch-Site")
            if (origins and origins != [f"http://{host}"]) or site not in (None, "same-origin", "none"):
                raise ApiError(403, "invalid_origin", "same-origin requests only")

    def _handle_get(self, path: str, query: dict[str, list[str]]) -> None:
        if path == "/api/v1/ai/settings":
            with closing(connect(self.config.db_path, self.config.timezone)) as db:
                self._send_json(200, llm.settings(db, self.config, self.source_id))
            return
        if path in ASSETS:
            self._send_asset(*ASSETS[path])
            return
        if path == "/api/v1/overview":
            self._send_bytes(200, self.server.overview_body(), JSON_TYPE)
            return
        if path == "/api/v1/history":
            self._history(query)
            return
        readers = {"/api/v1/batches": batches.history,
                   "/api/v1/experiments": experiments.history,
                   "/api/v1/diagnostics": diagnostics.analyze, "/api/v1/beans": beans.book,
                   "/api/v1/grinder-profiles": grinders.catalog,
                   "/api/v1/tastings": beans.tastings,
                   "/api/v1/learning": learning.summary}
        if path in readers:
            with self.server.reader() as db:
                result = readers[path](db, self.source_id)
            self._send_json(200, result)
            return
        if path == "/health":
            self._handle_health()
            return
        if path == "/api/v1/discovery":
            self._handle_discovery(_parse_bool(query, "refresh"))
            return
        if path == "/api/v1/source-shots":
            self._handle_list_shots(query)
            return
        if path == "/api/v1/export":
            self._handle_export(query)
            return
        if path == "/api/v1/sync":
            raise ApiError(
                405,
                "method_not_allowed",
                "use POST to trigger a read-only sync",
                headers={"Allow": "POST"},
            )
        parts = path.split("/")
        if (
            len(parts) >= 5
            and parts[1] == "api"
            and parts[2] == "v1"
            and parts[3] == "source-shots"
            and parts[4]
        ):
            shot_id = urllib.parse.unquote(parts[4])
            if len(parts) == 6 and parts[5] in ("golden", "similar"):
                with self.server.reader() as db:
                    try:
                        if parts[5] == "similar":
                            scopes = query.get("scope", ["recipe"])
                            if len(scopes) != 1 or scopes[0] not in similar.SCOPES:
                                raise ApiError(400, "invalid_parameter", "invalid similarity scope")
                            result = similar.search(db, self.source_id, shot_id, scopes[0], self.server.grids)
                        else:
                            result = golden.match(db, self.source_id, shot_id)
                    except KeyError:
                        raise self._shot_not_found(shot_id) from None
                self._send_json(200, result)
                return
            if len(parts) == 6 and parts[5] == "review":
                self._review(shot_id, query)
                return
            if len(parts) == 5:
                self._handle_shot_detail(shot_id, query)
                return
            if len(parts) == 6 and parts[5] == "features":
                self._handle_shot_features(shot_id, query)
                return
            if len(parts) == 6 and parts[5] == "assessment":
                self._handle_shot_assessment(shot_id, query)
                return
        raise ApiError(404, "not_found", "route not found")

    def _handle_post(self, path: str, query: dict[str, list[str]]) -> None:
        if path.startswith("/api/v1/ai/"):
            self._ai(path.removeprefix("/api/v1/ai/"))
            return
        operations = {"/api/v1/batches/preview": batches.preview, "/api/v1/batches": batches.apply,
                      "/api/v1/experiments": experiments.save, "/api/v1/sessions": sessions.save,
                      "/api/v1/grinder-profiles": grinders.save,
                      "/api/v1/batches/undo": batches.undo}
        if path in operations:
            self._review(None, query, operations[path])
            return
        if path == "/api/v1/beans":
            self._review(None, query)
            return
        if path == "/api/v1/sync":
            self._handle_sync(_query_value(query, "confirm_deletions"))
            return
        if path == "/api/v1/discovery":
            self._handle_discovery(True)
            return
        review = re.fullmatch(r"/api/v1/source-shots/([^/]+)/review", path)
        if review:
            self._review(urllib.parse.unquote(review[1]), query)
            return
        if path in (
            "/api/v1/history",
            "/api/v1/overview",
            "/api/v1/diagnostics",
            "/api/v1/tastings",
            "/health",
            "/api/v1/source-shots",
            "/api/v1/export",
        ) or path.startswith("/api/v1/source-shots/"):
            raise ApiError(
                405,
                "method_not_allowed",
                "use GET for this route",
                headers={"Allow": "GET"},
            )
        raise ApiError(404, "not_found", "route not found")

    def _history(self, query: dict[str, list[str]]) -> None:
        limit = _parse_int(query, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
        offset = _parse_int(query, "offset", 0, 0, 2**31 - 1)
        filters = {name: values[0] for name, values in query.items() if values[0]}
        with self.server.reader() as db:
            try:
                page = reviews.history(db, self.source_id, filters, limit, offset,
                                       _parse_bool(query, "include_deleted"), local_dates=_parse_bool(query, "local_dates"))
            except ValueError as exc:
                raise ApiError(400, "invalid_parameter", str(exc)) from None
        self._send_json(200, page)

    def _ai(self, action: str) -> None:
        operations = {"settings": llm.save, "models": llm.models, "test": llm.test_connection, "chat": coach.chat,
                      "report": coach.report, "cached": coach.report}
        if action not in operations:
            raise ApiError(404, "not_found", "unknown AI operation")
        try:
            payload = self._read_review()
            if not isinstance(payload, dict):
                raise llm.invalid()
            with closing(connect(self.config.db_path, self.config.timezone)) as db:
                db.execute("PRAGMA busy_timeout=1500")
                options = {"cached_only": True} if action == "cached" else {}
                result = operations[action](db, self.config, self.source_id, payload, **options)
        except llm.Error as exc:
            raise ApiError(exc.status, exc.code, str(exc)) from None
        except ValueError:
            raise ApiError(400, "invalid_ai_request", "请检查 AI 请求格式。") from None
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise ApiError(409, "database_busy", "database is busy") from None
            raise
        self._send_json(200, result)

    def _read_review(self) -> Any:
        if self.headers.get_content_type() != "application/json":
            raise ApiError(415, "invalid_content_type", "expected application/json")
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,12}", lengths[0])):
            raise ApiError(400, "invalid_length", "expected Content-Length")
        size = int(lengths[0])
        if size > 65536:
            raise ApiError(413, "body_too_large", "review exceeds 64 KiB")
        data = self.rfile.read(size)
        if len(data) != size:
            raise ApiError(400, "invalid_length", "incomplete body")
        return strict_json_loads(data)

    def _review(self, shot_id: str | None, query: dict[str, list[str]], operation=None) -> None:
        try:
            connection = (self.server.reader() if self.command == "GET"
                          else closing(connect(self.config.db_path, self.config.timezone)))
            with connection as db:
                if operation:
                    payload = self._read_review()
                    with db:
                        db.execute("PRAGMA busy_timeout=1000")
                        db.execute("BEGIN" if operation is batches.preview else "BEGIN IMMEDIATE")
                        result = operation(db, self.source_id, payload)
                elif shot_id is None:
                    result = beans.save(db, self.source_id, self._read_review())
                elif self.command == "POST":
                    result = reviews.save(db, self.source_id, shot_id, self._read_review())
                else:
                    window = _parse_int(query, "window", 30, 10, 100)
                    if window not in (10, 30, 100):
                        raise ApiError(400, "invalid_parameter", "window must be 10, 30 or 100")
                    result = review_detail(
                        db, self.source_id, shot_id, _parse_bool(query, "include_deleted"),
                        window=window, accepted_only=_parse_bool(query, "accepted_only"),
                    )
        except ValueError as exc:
            raise ApiError(400, "invalid_review", str(exc)) from None
        except KeyError:
            raise self._shot_not_found(shot_id) from None
        except (reviews.ReviewConflict, sessions.Conflict):
            raise ApiError(409, "review_conflict", "shot or review has changed") from None
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise ApiError(409, "database_busy", "database is busy, retry later") from None
            raise
        self._send_json(200, result)

    def _accepts_gzip(self) -> bool:
        wildcard = False
        for item in ",".join(self.headers.get_all("Accept-Encoding", [])).lower().split(","):
            coding, separator, weight = item.partition(";")
            match = re.fullmatch(r"q\s*=\s*(0(?:\.\d{0,3})?|1(?:\.0{0,3})?)", weight.strip())
            allowed = not separator or (match is not None and float(match[1]) > 0)
            if coding.strip() == "gzip":
                return allowed
            if coding.strip() == "*":
                wildcard = allowed
        return wildcard

    def _send_asset(self, filename: str, mime: str) -> None:
        path = UI / filename
        compressed = self._accepts_gzip()
        body, etag = self.server.asset(path, path.stat().st_mtime_ns, compressed)
        headers = {"ETag": etag, "Vary": "Accept-Encoding"}
        if compressed:
            headers["Content-Encoding"] = "gzip"
        tags = ",".join(self.headers.get_all("If-None-Match", [])).split(",")
        matched = any(tag.strip().removeprefix("W/") in ("*", etag) for tag in tags)
        self._send_bytes(304 if matched else 200, body, mime + "; charset=utf-8", headers,
                         cache_control="private, no-cache")

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        headers: dict[str, str] | None = None,
        *,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status)
        if self.command == "GET" and status == 200 and content_type == JSON_TYPE and len(body) >= 1024:
            self.send_header("Vary", "Accept-Encoding")
            if self._accepts_gzip():
                body = self.server.compress_json(body)
                self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD" and status != 304:
            self.wfile.write(body)

    def _send_json(
        self,
        status: int,
        payload: Any,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._send_bytes(status, _json_bytes(payload), JSON_TYPE, headers)

    def _send_api_error(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        error: dict[str, Any] = {"code": code, "message": message}
        if details is not None:
            error["details"] = details
        self._send_json(status, {"error": error}, headers)

    def _handle_health(self) -> None:
        source = self.source_id
        connection = connect(self.config.db_path, self.config.timezone)
        try:
            row = connection.execute("PRAGMA user_version").fetchone()
            schema_version = int(row[0]) if row is not None else None
            connection.execute("SELECT 1").fetchone()
            last_sync = get_sync_state(connection, source)
            notifications = notify.health(connection, source, self.config.notify_destinations)
        except Exception as exc:
            raise ApiError(
                503,
                "database_error",
                f"database health check failed: {type(exc).__name__}",
            ) from exc
        finally:
            connection.close()
        self._send_json(
            200,
            {
                "status": "ok",
                "service": "quality-lab",
                "version": __version__,
                "schema_version": SCHEMA_VERSION,
                "database_schema_version": schema_version,
                "timezone": self.config.timezone,
                "source_instance": source,
                "last_sync": last_sync,
                "sync_configured": bool(self.config.base_url or self.config.discovery_subnets),
                "discovery": self.server.discovery_payload(),
                "incremental_sync": self.server.incremental_status,
                "notifications": notifications,
            },
        )

    def _handle_list_shots(self, query: dict[str, list[str]]) -> None:
        limit = _parse_int(query, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
        offset = _parse_int(query, "offset", 0, 0, 2**31 - 1)
        include_deleted = _parse_bool(query, "include_deleted")
        connection = connect(self.config.db_path, self.config.timezone)
        try:
            total, items = list_source_shots(
                connection,
                self.source_id,
                limit=limit,
                offset=offset,
                include_deleted=include_deleted,
            )
        finally:
            connection.close()
        self._send_json(
            200,
            {
                "source_instance": self.source_id,
                "total": total,
                "limit": limit,
                "offset": offset,
                "items": items,
            },
        )

    def _handle_shot_detail(self, shot_id: str, query: dict[str, list[str]]) -> None:
        include_deleted = _parse_bool(query, "include_deleted")
        connection = connect(self.config.db_path, self.config.timezone)
        try:
            detail = get_source_shot_detail(
                connection,
                self.source_id,
                shot_id,
                include_deleted=include_deleted,
            )
        except KeyError:
            raise self._shot_not_found(shot_id) from None
        finally:
            connection.close()
        self._send_json(200, detail)

    def _handle_shot_features(self, shot_id: str, query: dict[str, list[str]]) -> None:
        include_deleted = _parse_bool(query, "include_deleted")
        connection = connect(self.config.db_path, self.config.timezone)
        try:
            payload = get_source_shot_features(
                connection,
                self.source_id,
                shot_id,
                include_deleted=include_deleted,
            )
        except KeyError:
            raise self._shot_not_found(shot_id) from None
        finally:
            connection.close()
        self._send_json(200, payload)

    def _handle_shot_assessment(self, shot_id: str, query: dict[str, list[str]]) -> None:
        include_deleted = _parse_bool(query, "include_deleted")
        connection = connect(self.config.db_path, self.config.timezone)
        try:
            payload = get_source_shot_assessment(
                connection,
                self.source_id,
                shot_id,
                include_deleted=include_deleted,
            )
        except KeyError:
            raise self._shot_not_found(shot_id) from None
        finally:
            connection.close()
        self._send_json(200, payload)

    def _handle_export(self, query: dict[str, list[str]]) -> None:
        export_format = (_query_value(query, "format") or "json").strip().lower()
        if export_format not in ("json", "csv"):
            raise ApiError(
                400, "invalid_parameter", "query parameter format must be json or csv"
            )
        include_deleted = _parse_bool(query, "include_deleted")
        now = utc_now_iso()
        connection = connect(self.config.db_path, self.config.timezone)
        try:
            content, content_type = render_export(
                connection,
                self.source_id,
                export_format,
                include_deleted=include_deleted,
                now_factory=lambda: now,
            )
        finally:
            connection.close()
        stamp = now.replace("-", "").replace(":", "")
        filename = f"quality_lab_export_{stamp}.{export_format}"
        self._send_bytes(
            200,
            content.encode("utf-8"),
            content_type,
            {"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    def _handle_sync(self, confirm_deletions: str | None) -> None:
        url, source = self.server.sync_target()
        if not url:
            raise ApiError(
                400,
                "sync_not_configured",
                "Decaid URL is not configured and no unique Decaid service was discovered",
                details=self.server.discovery_payload(),
            )
        try:
            summary = _run_sync(self.config, url, source, confirm_deletions)
        except SyncInProgress as exc:
            raise ApiError(409, "sync_in_progress", str(exc)) from None
        except DecaidClientError as exc:
            raise ApiError(400, "invalid_source_config", str(exc)) from None
        except OSError as exc:
            raise ApiError(503, "storage_error", "sync staging failed") from exc
        except sqlite3.Error as exc:
            raise ApiError(503, "database_error", "database sync failed") from exc
        except SyncFatalError as exc:
            raise ApiError(
                502, "source_unavailable", str(exc), details={"sync": exc.summary}
            ) from None
        self._send_json(200, summary)

    def _handle_discovery(self, refresh: bool) -> None:
        if not self.config.discovery_subnets:
            raise ApiError(400, "discovery_not_configured", "QUALITY_LAB_DISCOVERY_SUBNETS is not configured")
        result = self.server.ensure_discovered(force=refresh)
        self._send_json(200, result.to_json())

    def _shot_not_found(self, shot_id: str) -> ApiError:
        display_id = shot_id if len(shot_id) <= 200 else shot_id[:200] + "..."
        return ApiError(
            404,
            "shot_not_found",
            f"source shot {display_id!r} not found",
        )


def _run_sync(config: Config, url: str, source: str, confirm_deletions: str | None = None) -> dict[str, Any]:
    client = DecaidClient(url, config.api_token if config.base_url else None)
    with closing(connect(config.db_path, config.timezone)) as connection:
        return perform_sync(connection, client, source, confirm_deletions=confirm_deletions,
                            destinations=config.notify_destinations)


class QualityLabHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, config: Config, server_address: tuple[str, int] | None = None):
        self.config = config
        if config.ai_api_key and urllib.parse.urlsplit(config.ai_base_url).scheme == "http":
            LOGGER.warning("The configured AI endpoint uses unencrypted HTTP for the API key and request content")
        self.grids = similar.GridCache()
        self.asset = lru_cache(maxsize=2 * len(ASSETS))(_asset)
        self._reader_lock = threading.Lock()
        self._idle_reader: sqlite3.Connection | None = None
        self._idle_file_id = None
        self._overview_lock = threading.Lock()
        self._overview_db: sqlite3.Connection | None = None
        self._overview_file_id = None
        self._overview: _OverviewSnapshot | None = None
        source = (
            _restore_source_id(config)
            if not config.base_url and config.discovery_subnets
            else config.source_id
        )
        self._target = (config.base_url, source)
        self._incremental: IncrementalSync | None = None
        self.incremental_status: dict[str, Any] | None = None
        if config.incremental_interval_seconds and (config.base_url or config.discovery_subnets):
            self.incremental_status = {"interval_seconds": config.incremental_interval_seconds, "status": "waiting"}
        self._discovery_result: DiscoveryResult | None = None
        self._discovery_lock = threading.Lock()
        self._stop_sync = threading.Event()
        super().__init__(
            server_address or (config.host, config.port),
            QualityLabHandler,
        )

    def server_bind(self) -> None:
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    @property
    def active_source_id(self) -> str:
        return self._target[1]

    def _file_id(self) -> tuple[int, int] | None:
        if str(self.config.db_path) == ":memory:":
            return None
        stat = self.config.db_path.stat()
        return stat.st_dev, stat.st_ino

    def _new_reader(self) -> sqlite3.Connection:
        db = connect(self.config.db_path, self.config.timezone, check_same_thread=False)
        try:
            db.execute("PRAGMA query_only = ON")
            return db
        except sqlite3.Error:
            db.close()
            raise

    @contextmanager
    def reader(self) -> Iterator[sqlite3.Connection]:
        with self._reader_lock:
            file_id = self._file_id()
            db, self._idle_reader = self._idle_reader, None
            if db is not None and self._idle_file_id != file_id:
                db.close()
                db = None
        if db is None:
            db = self._new_reader()
        try:
            with db:
                db.execute("BEGIN")
                yield db
            with self._reader_lock:
                if self._idle_reader is None and not self._stop_sync.is_set():
                    self._idle_reader = db
                    self._idle_file_id = file_id
                    db = None
        finally:
            if db is not None:
                db.close()

    def compress_json(self, body: bytes) -> bytes:
        snapshot = self._overview
        if snapshot is None or snapshot.body is not body:
            return gzip.compress(body, compresslevel=1, mtime=0)
        with self._overview_lock:
            if snapshot.compressed is not None:
                return snapshot.compressed
            compressed = gzip.compress(body, compresslevel=1, mtime=0)
            if len(body) + len(compressed) <= MAX_OVERVIEW_BYTES:
                snapshot.compressed = compressed
            return compressed

    def overview_body(self) -> bytes:
        with self._overview_lock:
            if self._stop_sync.is_set():
                raise ApiError(503, "service_unavailable", "server shutting down")
            source = self.active_source_id
            zone = self.config.timezone
            file_id = self._file_id()
            if self._overview_db is not None and self._overview_file_id != file_id:
                self._overview_db.close()
                self._overview_db = None
                self._overview = None
            if self._overview_db is None:
                self._overview_db = self._new_reader()
                self._overview_file_id = file_id
            db = self._overview_db
            version = db.execute("PRAGMA data_version").fetchone()[0]
            key = (source, zone, overview.today(zone), version)
            if self._overview is not None and self._overview.key == key:
                return self._overview.body
            with db:
                db.execute("BEGIN")
                result = overview.overview(db, source, zone)
            body = _json_bytes(result)
            self._overview = _OverviewSnapshot(key, body) if len(body) <= MAX_OVERVIEW_BYTES else None
            return body

    def server_close(self) -> None:
        self._stop_sync.set()
        super().server_close()
        with self._reader_lock:
            if self._idle_reader is not None:
                self._idle_reader.close()
                self._idle_reader = None
        with self._overview_lock:
            if self._overview_db is not None:
                self._overview_db.close()
                self._overview_db = None
                self._overview = None

    def sync_target(self) -> tuple[str | None, str]:
        if not self._target[0] and self.config.discovery_subnets:
            self.ensure_discovered()
        return self._target

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        scheduled = self.config.sync_interval_seconds or self.config.incremental_interval_seconds
        if not scheduled and not self.config.base_url and self.config.discovery_subnets:
            try:
                self.ensure_discovered()
            except (OSError, ValueError) as exc:
                LOGGER.warning("initial Decaid discovery failed: %s", exc)
        worker = None
        if scheduled and (self.config.base_url or self.config.discovery_subnets):
            worker = threading.Thread(target=self._periodic_sync, daemon=True)
            worker.start()
        notifier = threading.Thread(target=self._notify_loop, daemon=True)
        notifier.start()
        analyst = threading.Thread(target=self._ai_loop, daemon=True)
        analyst.start()
        try:
            super().serve_forever(poll_interval)
        finally:
            self._stop_sync.set()
            for thread in (worker, notifier, analyst):
                if thread is not None:
                    thread.join(timeout=1)

    def _ai_loop(self) -> None:
        while not self._stop_sync.is_set():
            try:
                with closing(connect(self.config.db_path, self.config.timezone)) as db:
                    source = self.active_source_id
                    queued = db.execute("SELECT 1 FROM ai_jobs WHERE source_instance=? LIMIT 1", (source,)).fetchone()
                    if queued and coach.drain(db, self.config, source):
                        continue
            except llm.Error as exc:
                LOGGER.warning("automatic analysis failed: %s", exc.code)
            except (sqlite3.Error, OSError, ValueError) as exc:
                LOGGER.warning("automatic analysis failed: %s", type(exc).__name__)
            self._stop_sync.wait(5)

    def _notify_loop(self) -> None:
        while not self._stop_sync.is_set():
            try:
                with closing(connect(self.config.db_path, self.config.timezone)) as db:
                    notify.drain(db, source=self.active_source_id, destinations=self.config.notify_destinations,
                                 ui_base_url=self.config.ui_base_url,
                                 zone=self.config.timezone, include_bean=self.config.notify_include_bean,
                                 now=utc_now_iso())
            except (sqlite3.Error, OSError, ValueError) as exc:
                LOGGER.warning("notification delivery failed: %s", type(exc).__name__)
            if not self.config.notify_destinations:
                return
            self._stop_sync.wait(NOTIFY_INTERVAL_SECONDS)

    def _poll_shots(self, url: str, source: str) -> None:
        if self._incremental is None or self._incremental.source != source:
            token = self.config.api_token if self.config.base_url else None
            client = DecaidClient(url, token, max_retries=0)
            self._incremental = IncrementalSync(client, source, self.config.notify_destinations)
        with closing(connect(self.config.db_path, self.config.timezone)) as db:
            result = self._incremental.poll(db)
        checked = utc_now_iso()
        status = {
            "interval_seconds": self.config.incremental_interval_seconds,
            "source_instance": source,
            "status": result["status"],
            "checked_at": checked,
            "not_modified": result["not_modified"],
            "processed": result["processed"],
        }
        if self.incremental_status and self.incremental_status.get("source_instance") == source:
            status["changed_at"] = self.incremental_status.get("changed_at")
        if any(result.get(key) for key in ("revision_created", "updated", "restored", "catalog_changed")):
            status["changed_at"] = checked
        self.incremental_status = status

    def _periodic_sync(self) -> None:
        full_interval = self.config.sync_interval_seconds
        poll_interval = self.config.incremental_interval_seconds
        next_full = 0.0 if full_interval else float("inf")
        next_poll = 0.0 if poll_interval else float("inf")
        while not self._stop_sync.is_set():
            try:
                url, source = self.sync_target()
            except (OSError, ValueError) as exc:
                LOGGER.warning("Decaid discovery failed: %s", type(exc).__name__)
                self._stop_sync.wait(REDISCOVERY_DELAY_SECONDS)
                continue
            if not url:
                self._stop_sync.wait(REDISCOVERY_DELAY_SECONDS)
                continue
            if self._stop_sync.is_set():
                break
            full = next_full <= next_poll
            try:
                if full:
                    _run_sync(self.config, url, source)
                else:
                    self._poll_shots(url, source)
            except SyncInProgress:
                pass
            except (SyncFatalError, DecaidClientError, sqlite3.Error, OSError, ValueError) as exc:
                LOGGER.warning("scheduled sync failed: %s", type(exc).__name__)
                if not full and self.incremental_status:
                    self.incremental_status = {
                        **self.incremental_status, "status": "failed", "checked_at": utc_now_iso(),
                        "processed": 0, "not_modified": False,
                    }
                if not self.config.base_url and isinstance(exc, (DecaidClientError, SyncFatalError)):
                    with self._discovery_lock:
                        if self._target == (url, source):
                            self._target = (None, source)
                            self._discovery_result = None
                            self._incremental = None
                    self._stop_sync.wait(REDISCOVERY_DELAY_SECONDS)
                    continue
            if full:
                next_full = time.monotonic() + full_interval
            else:
                next_poll = time.monotonic() + poll_interval
            self._stop_sync.wait(max(0, min(next_full, next_poll) - time.monotonic()))

    def ensure_discovered(self, *, force: bool = False) -> DiscoveryResult:
        if self.config.base_url:
            result = DiscoveryResult("explicit", "", selected=None)
            self._discovery_result = result
            return result
        with self._discovery_lock:
            if self._discovery_result is not None and not force and self._discovery_result.status == "selected":
                return self._discovery_result
            result = discover(
                parse_subnets(self.config.discovery_subnets),
                port=self.config.discovery_port,
                timeout=self.config.discovery_timeout_seconds,
            )
            self._discovery_result = result
            if result.selected is not None:
                source = source_instance_for_url(self.config.source_id, result.selected.url)
                self._target = (result.selected.url, source)
            else:
                self._target = (None, self.active_source_id)
            return result

    def discovery_payload(self) -> dict[str, Any] | None:
        if self.config.base_url:
            return {"status": "explicit", "checked_at": None, "candidates": [], "selected_url": self.config.base_url, "selected_info": None, "error": None}
        return self._discovery_result.to_json() if self._discovery_result else None


def create_server(config: Config) -> QualityLabHTTPServer:
    return QualityLabHTTPServer(config)
