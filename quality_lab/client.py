from __future__ import annotations

import http.client
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .canonical import SourceDataError, shot_id_from_shot, strict_json_loads

DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF_SECONDS = 0.25
DEFAULT_MAX_RESPONSE_BYTES = 32 * 1024 * 1024
CATALOGS = ("beans", "bean-batches", "grinders")
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_RETRYABLE_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, OSError)


class DecaidClientError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class DecaidNotFoundError(DecaidClientError):
    pass


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise DecaidClientError(
            f"Decaid GET {urllib.parse.urlsplit(req.full_url).path} returned redirect HTTP {code}; redirects are not followed",
            status=code,
        )


def validate_base_url(base_url: str) -> str:
    if not isinstance(base_url, str) or not base_url.strip():
        raise DecaidClientError("Decaid base URL must not be empty")
    candidate = base_url.strip()
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in candidate):
        raise DecaidClientError("Decaid base URL must not contain control characters")
    try:
        parts = urllib.parse.urlsplit(candidate)
        port = parts.port
    except ValueError as exc:
        raise DecaidClientError("invalid Decaid host or port") from exc
    if port == 0 or any(char.isspace() for char in parts.netloc):
        raise DecaidClientError("invalid Decaid host or port")
    if parts.scheme not in ("http", "https"):
        raise DecaidClientError("Decaid base URL must use http or https")
    if not parts.hostname:
        raise DecaidClientError("Decaid base URL must include a host")
    if parts.username is not None or parts.password is not None:
        raise DecaidClientError("Decaid base URL must not contain credentials")
    if parts.query or parts.fragment:
        raise DecaidClientError("Decaid base URL must not contain a query or fragment")
    return candidate.rstrip("/")


class DecaidClient:
    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    ) -> None:
        self._base_url = validate_base_url(base_url)
        if token is not None and any(
            ord(char) < 0x20 or ord(char) == 0x7F for char in token
        ):
            raise DecaidClientError("Decaid token contains invalid characters")
        destination = urllib.parse.urlsplit(self._base_url)
        if token and destination.scheme == "http" and destination.hostname not in ("127.0.0.1", "localhost", "::1"):
            logging.getLogger(__name__).warning("Decaid bearer token will travel over unencrypted HTTP")
        self._token = token or None
        self._timeout = timeout
        self._max_retries = max(0, int(max_retries))
        self._backoff_seconds = max(0.0, float(backoff_seconds))
        self._max_response_bytes = max(1, int(max_response_bytes))
        self._opener = urllib.request.build_opener(_NoRedirectHandler())

    def __repr__(self) -> str:
        return f"DecaidClient(base_url={self._base_url!r}, token={'configured' if self._token else 'none'})"

    def get_shot_ids(self) -> list[str]:
        payload = self._get_json("/api/v1/shots/ids")
        if not isinstance(payload, list):
            raise DecaidClientError("Decaid shot id response must be a JSON array")
        ids: list[str] = []
        for entry in payload:
            if not isinstance(entry, str) or not entry:
                raise DecaidClientError("Decaid shot id response contains a non-string id")
            if any(ord(char) < 0x20 or ord(char) == 0x7F for char in entry):
                raise DecaidClientError("Decaid shot id response contains an invalid id")
            ids.append(entry)
        return ids

    def get_catalog(self, kind: str) -> list[dict]:
        if kind not in CATALOGS:
            raise ValueError("unknown Decaid catalog")
        body, _ = self._get_once("/api/v1/" + kind)
        items = strict_json_loads(body)
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise DecaidClientError("invalid Decaid catalog")
        return items

    def get_dial_catalog(self, etag: str | None) -> tuple[dict | None, str | None]:
        body, validator = self._get_once("/api/v1/store/trace-pro-quality-lab-v1?full=1", etag)
        if body is None:
            return None, etag
        snapshots = strict_json_loads(body)
        if not isinstance(snapshots, dict):
            raise DecaidClientError("invalid Trace Pro catalog")
        return snapshots, validator

    def get_recent_shots(self, etag: str | None) -> tuple[list[dict] | None, str | None]:
        path = "/api/v1/shots?limit=5"
        body, validator = self._get_once(path, etag)
        if body is None:
            return None, etag
        page = strict_json_loads(body)
        items = page.get("items") if isinstance(page, dict) else None
        if not isinstance(items, list) or len(items) > 5:
            raise DecaidClientError("invalid recent Decaid shots page")
        for item in items:
            shot_id_from_shot(item)
        return items, validator

    def _get_manifest(self) -> dict[str, Any]:
        payload = self._get_json("/api/v1/manifest")
        if not isinstance(payload, dict):
            raise DecaidClientError("Decaid manifest response must be a JSON object")
        return payload

    def _get_info(self) -> dict[str, Any]:
        payload = self._get_json("/api/v1/info")
        if not isinstance(payload, dict):
            raise DecaidClientError("Decaid info response must be a JSON object")
        return payload

    def get_shot(self, shot_id: str) -> dict[str, Any]:
        if not isinstance(shot_id, str) or not shot_id:
            raise DecaidClientError("shot id must be a non-empty string")
        encoded = urllib.parse.quote(shot_id, safe="")
        payload = self._get_json(f"/api/v1/shots/{encoded}")
        if not isinstance(payload, dict):
            raise DecaidClientError(f"Decaid shot {shot_id} response must be a JSON object")
        returned_id = payload.get("id")
        if returned_id != shot_id:
            raise SourceDataError(f"Decaid shot {shot_id} response id does not match request")
        return payload

    def _get_json(self, path: str) -> Any:
        last_error: DecaidClientError | None = None
        for attempt in range(self._max_retries + 1):
            try:
                body, _ = self._get_once(path)
                return strict_json_loads(body)
            except DecaidNotFoundError:
                raise
            except SourceDataError:
                raise
            except DecaidClientError as exc:
                last_error = exc
                retryable = (
                    exc.status in _RETRYABLE_STATUS if exc.status is not None
                    else isinstance(exc.__cause__, _RETRYABLE_ERRORS)
                )
                if not retryable or attempt >= self._max_retries:
                    raise
            if self._backoff_seconds > 0:
                time.sleep(self._backoff_seconds * (2**attempt))
        assert last_error is not None
        raise last_error

    def _get_once(self, path: str, etag: str | None = None) -> tuple[bytes | None, str | None]:
        headers = {"Accept": "application/json"}
        if etag and re.fullmatch(r'(?:W/)?"[!#-~]{1,128}"', etag):
            headers["If-None-Match"] = etag
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        request = urllib.request.Request(self._base_url + path, headers=headers, method="GET")
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                validator = response.headers.get("ETag")
                body = response.read(self._max_response_bytes + 1)
        except urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
            if status == 304 and "If-None-Match" in headers:
                return None, etag
            message = f"Decaid GET {path} failed with HTTP {status}"
            if status == 404:
                raise DecaidNotFoundError(message, status=status) from None
            error = DecaidClientError(message, status=status)
            raise error from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            message = f"Decaid GET {path} failed: {type(exc).__name__}: {reason}"
            error = DecaidClientError(message)
            raise error from exc
        if len(body) > self._max_response_bytes:
            raise DecaidClientError(
                f"Decaid GET {path} response exceeds {self._max_response_bytes} bytes"
            )
        return body, validator
