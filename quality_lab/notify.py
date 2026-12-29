from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import json
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Iterable, Sequence
from zoneinfo import ZoneInfo

from . import __version__
from .advice import recorded_dose
from .profiles import display_name, is_maintenance
from .time_utils import local_datetime, parse_iso_datetime, to_utc_iso

KIND = "shot.created"
DIGEST = "shots.digest"
CHANNELS = ("webhook", "home_assistant", "bark")
STATUSES = ("pending", "sent", "failed", "cancelled")
INDIVIDUAL_PER_SYNC = 3
RETRY_DELAYS = (60, 300, 900)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
FRESHNESS = timedelta(minutes=30)
FUTURE_SKEW = timedelta(seconds=60)
EXPIRY = timedelta(hours=2)
TIMEOUT_SECONDS = 5
MAX_RESPONSE_BYTES = 4096
BARK_DEFAULT_SERVER = "https://api.day.app"
MIN_SECRET_LENGTH = 16

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS notification_baseline (
    source_instance TEXT PRIMARY KEY,
    established_at TEXT NOT NULL
);
INSERT OR IGNORE INTO notification_baseline (source_instance, established_at)
    SELECT DISTINCT source_instance, strftime('%Y-%m-%dT%H:%M:%fZ', 'now') FROM source_shots;
CREATE TABLE IF NOT EXISTS notification_outbox (
    id INTEGER PRIMARY KEY,
    source_instance TEXT NOT NULL,
    source_shot_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('shot.created', 'shots.digest')),
    fingerprint TEXT NOT NULL,
    item_count INTEGER NOT NULL DEFAULT 1,
    shot_timestamp_utc TEXT NOT NULL,
    feature_input_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'sent', 'failed', 'cancelled')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL,
    last_error TEXT,
    UNIQUE (source_instance, source_shot_id, kind, fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_notification_outbox_due ON notification_outbox (status, next_attempt_at);
"""


@dataclass(frozen=True)
class Destination:
    channel: str
    url: str = field(repr=False)
    secret: str | None = field(default=None, repr=False)

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(f"{self.channel}\n{self.url}".encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class NewShot:
    shot_id: str
    timestamp_utc: str | None
    feature_input_hash: str


def is_local_host(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        return address.is_loopback or address.is_private or address.is_link_local
    name = host.lower()
    return name == "localhost" or name.endswith((".localhost", ".local", ".lan", ".home.arpa")) or "." not in name


def _parts(value: str, name: str) -> urllib.parse.SplitResult:
    if any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F for char in value) or "#" in value or "?" in value:
        raise ValueError(f"{name} must be an absolute http or https URL without spaces, a query or a fragment")
    try:
        parts = urllib.parse.urlsplit(value)
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"{name} must be an absolute http or https URL with a valid port") from exc
    if parts.netloc.rsplit("@", 1)[-1].endswith(":") or (port is not None and not 1 <= port <= 65535):
        raise ValueError(f"{name} must be an absolute http or https URL with a valid port")
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError(f"{name} must be an absolute http or https URL")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"{name} must not contain credentials")
    return parts


def validate_notify_url(value: str, name: str) -> str:
    parts = _parts(value, name)
    if parts.scheme == "http" and not is_local_host(parts.hostname):
        raise ValueError(f"{name} may use http only for a local network host")
    return value


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == "localhost"


def validate_ui_base_url(value: str, name: str) -> str:
    parts = _parts(value, name)
    if parts.scheme == "http" and not _is_loopback(parts.hostname):
        raise ValueError(f"{name} must use https unless it is a loopback address")
    return value


def deep_link(ui_base_url: str | None, source: str, shot_id: str, view: str) -> str | None:
    if not ui_base_url:
        return None
    fragment = urllib.parse.urlencode({"source": source, "shot": shot_id, "view": view}, quote_via=urllib.parse.quote)
    return f"{ui_base_url}#{fragment}"


def links(ui_base_url: str | None, source: str, shot_id: str) -> dict[str, str]:
    taste = deep_link(ui_base_url, source, shot_id, "taste")
    report = deep_link(ui_base_url, source, shot_id, "report")
    return {"taste": taste, "report": report} if taste else {}


def has_baseline(db: sqlite3.Connection, source: str) -> bool:
    return db.execute("SELECT 1 FROM notification_baseline WHERE source_instance = ?", (source,)).fetchone() is not None


def establish_baseline(db: sqlite3.Connection, source: str, now: str) -> None:
    db.execute("INSERT OR IGNORE INTO notification_baseline (source_instance, established_at) VALUES (?, ?)",
               (source, now))


def cancel_pending(db: sqlite3.Connection, source: str, shot_id: str, reason: str) -> None:
    db.execute("UPDATE notification_outbox SET status = 'cancelled', last_error = ? "
               "WHERE source_instance = ? AND source_shot_id = ? AND status = 'pending'", (reason, source, shot_id))


def _fresh(timestamp_utc: str | None, current) -> bool:
    stamp = parse_iso_datetime(timestamp_utc)
    return stamp is not None and stamp.tzinfo is not None and current - FRESHNESS <= stamp <= current + FUTURE_SKEW


def _insert(db: sqlite3.Connection, source: str, kind: str, shot: NewShot, count: int,
            destination: Destination, now: str) -> None:
    db.execute(
        """INSERT OR IGNORE INTO notification_outbox
           (source_instance, source_shot_id, kind, fingerprint, item_count, shot_timestamp_utc,
            feature_input_hash, created_at, status, attempts, next_attempt_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?)""",
        (source, shot.shot_id, kind, destination.fingerprint, count, shot.timestamp_utc,
         shot.feature_input_hash, now, now),
    )


def _queueable(db: sqlite3.Connection, source: str, shot_id: str) -> bool:
    row = db.execute(
        """SELECT eligible, state, rating, version, soft_deleted_at, profile_title FROM lab_shots
           WHERE source_instance = ? AND source_shot_id = ?""",
        (source, shot_id),
    ).fetchone()
    if row is None or not row["eligible"] or row["soft_deleted_at"] or row["state"] != "pending":
        return False
    if row["rating"] is not None or row["version"]:
        return False
    return bool(row["profile_title"] and row["profile_title"].strip()) and not is_maintenance(row["profile_title"])


def queue_new_shots(db: sqlite3.Connection, source: str, shots: Sequence[NewShot],
                    destinations: Sequence[Destination], now: str) -> None:
    if not destinations or not shots or not has_baseline(db, source):
        return
    current = parse_iso_datetime(now)
    fresh = sorted((shot for shot in shots if _fresh(shot.timestamp_utc, current)
                    and _queueable(db, source, shot.shot_id)),
                   key=lambda shot: parse_iso_datetime(shot.timestamp_utc), reverse=True)
    individual, overflow = fresh[:INDIVIDUAL_PER_SYNC], fresh[INDIVIDUAL_PER_SYNC:]
    for destination in destinations:
        for shot in individual:
            _insert(db, source, KIND, shot, 1, destination, now)
        if overflow:
            _insert(db, source, DIGEST, overflow[0], len(overflow), destination, now)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _headers() -> dict[str, str]:
    return {"User-Agent": f"DecaidQualityLab/{__version__}", "Accept": "application/json"}


def _event_id(source: str, shot_id: str, kind: str, fingerprint: str) -> str:
    digest = hashlib.sha256(f"{source}\n{shot_id}\n{kind}\n{fingerprint}".encode("utf-8")).hexdigest()
    return "qlab-" + digest[:32]


def _request(destination: Destination, body: dict[str, Any], now: str) -> urllib.request.Request:
    if destination.channel == "bark":
        query = {"group": "quality-lab", "level": "active"}
        if body.get("links", {}).get("taste"):
            query["url"] = body["links"]["taste"]
        path = f"/{urllib.parse.quote(body['title'], safe='')}/{urllib.parse.quote(body['message'], safe='')}"
        return urllib.request.Request(f"{destination.url}{path}?{urllib.parse.urlencode(query)}",
                                      method="GET", headers=_headers())
    data = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    headers = {**_headers(), "Content-Type": "application/json"}
    if destination.secret:
        stamp = str(int(parse_iso_datetime(now).timestamp()))
        digest = hmac.new(destination.secret.encode("utf-8"), stamp.encode("ascii") + b"." + data,
                          hashlib.sha256).hexdigest()
        headers.update({"X-Quality-Lab-Timestamp": stamp, "X-Quality-Lab-Event-Id": body["event_id"],
                        "X-Quality-Lab-Signature": f"sha256={digest}"})
    return urllib.request.Request(destination.url, data=data, method="POST", headers=headers)


def _bark_rejected(payload: bytes) -> bool:
    try:
        decoded = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    return isinstance(decoded, dict) and decoded.get("code", 200) != 200


def _deliver(destination: Destination, body: dict[str, Any], now: str, opener) -> str | None:
    try:
        request = _request(destination, body, now)
    except (ValueError, TypeError):
        return "bad_config"
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            payload = response.read(MAX_RESPONSE_BYTES)
            status = response.status
    except urllib.error.HTTPError as exc:
        exc.close()
        return f"http_{exc.code}"
    except TimeoutError:
        return "timeout"
    except urllib.error.URLError as exc:
        return "timeout" if isinstance(exc.reason, TimeoutError) else "network"
    except (http.client.HTTPException, OSError):
        return "network"
    except Exception:
        return "internal"
    if not 200 <= status < 300:
        return f"http_{status}"
    if destination.channel == "bark" and _bark_rejected(payload):
        return "bark_rejected"
    return None


def _retryable(error: str) -> bool:
    if error in ("timeout", "network", "internal"):
        return True
    code = error.removeprefix("http_")
    return code in ("408", "429") or (code.isdigit() and 500 <= int(code) <= 599)


def _current(db: sqlite3.Connection, row: sqlite3.Row) -> tuple[sqlite3.Row | None, str | None]:
    shot = db.execute(
        """SELECT s.source_shot_id, s.profile_title, s.shot_timestamp_utc, s.actual_dose_weight, s.duration_seconds,
                  s.state, s.version, s.rating, s.eligible, s.soft_deleted_at, s.lot, s.mill, s.dial, s.coffee,
                  s.roaster, r.feature_input_hash,
                  json_extract(r.canonical_json, '$.workflow.context.targetDoseWeight') AS target_dose
           FROM lab_shots s JOIN source_shot_revisions r ON r.id = s.current_revision_id
           WHERE s.source_instance = ? AND s.source_shot_id = ?""",
        (row["source_instance"], row["source_shot_id"]),
    ).fetchone()
    if shot is None:
        return None, "ineligible"
    if shot["soft_deleted_at"]:
        return None, "deleted"
    if not shot["profile_title"] or is_maintenance(shot["profile_title"]):
        return None, "ineligible"
    if shot["shot_timestamp_utc"] != row["shot_timestamp_utc"] or shot["feature_input_hash"] != row["feature_input_hash"]:
        return None, "revised"
    if not shot["eligible"] or shot["state"] != "pending" or shot["rating"] is not None or shot["version"]:
        return None, "ineligible"
    return shot, None


def _body(row: sqlite3.Row, shot: sqlite3.Row, zone: ZoneInfo, include_bean: bool, now: str,
          event_id: str, source: str, ui_base_url: str | None) -> dict[str, Any]:
    shot_id = row["source_shot_id"]
    link_set = links(ui_base_url, source, shot_id)
    body: dict[str, Any] = {"event_id": event_id, "created_at": now, "source_instance": source,
                            "title": "新萃取待品饮", "type": row["kind"]}
    if row["kind"] == DIGEST:
        body["message"] = f"另有 {row['item_count']} 杯新萃取待品饮"
        body["shot"] = {"id": shot_id, "count": row["item_count"]}
    else:
        local = local_datetime(shot["shot_timestamp_utc"], zone)
        profile = display_name(shot["profile_title"]) or shot["profile_title"] or "未知配方"
        time_text = local.strftime("%m-%d %H:%M") if local else "时间未知"
        message = f"{profile} · {time_text}"
        dose, origin = recorded_dose(None, shot["actual_dose_weight"], shot["target_dose"])
        if origin == "target":
            dose = None
        if dose:
            message += f" · {dose:g} g"
        summary = {"id": shot_id, "time": local.isoformat(timespec="minutes") if local else None,
                   "profile": profile, "dose_g": dose, "duration_s": shot["duration_seconds"]}
        if include_bean:
            summary.update(batch=shot["lot"], grinder=shot["mill"], setting=shot["dial"],
                           coffee=shot["coffee"], roaster=shot["roaster"])
        body["message"] = message
        body["shot"] = summary
    if link_set:
        body["links"] = link_set
    return body


def _advance(db: sqlite3.Connection, row_id: int, status: str, error: str | None, attempts: int,
             next_attempt_at: str | None = None) -> None:
    db.execute("UPDATE notification_outbox SET status = ?, last_error = ?, attempts = ?, "
               "next_attempt_at = coalesce(?, next_attempt_at) WHERE id = ?",
               (status, error, attempts, next_attempt_at, row_id))


def _send_row(db: sqlite3.Connection, row: sqlite3.Row, destination: Destination, *, zone: ZoneInfo,
              include_bean: bool, ui_base_url: str | None, now: str, current, opener) -> str:
    shot, reason = _current(db, row)
    if shot is None:
        _advance(db, row["id"], "cancelled", reason, row["attempts"])
        return "cancelled"
    event_id = _event_id(row["source_instance"], row["source_shot_id"], row["kind"], row["fingerprint"])
    body = _body(row, shot, zone, include_bean, now, event_id, row["source_instance"], ui_base_url)
    error = _deliver(destination, body, now, opener)
    attempts = row["attempts"] + 1
    if error is None:
        _advance(db, row["id"], "sent", None, attempts)
        return "sent"
    if _retryable(error) and attempts < MAX_ATTEMPTS:
        retry_at = to_utc_iso(current + timedelta(seconds=RETRY_DELAYS[attempts - 1]))
        db.execute("UPDATE notification_outbox SET attempts = ?, last_error = ?, next_attempt_at = ? WHERE id = ?",
                   (attempts, error, retry_at, row["id"]))
        return "retry"
    _advance(db, row["id"], "failed", error, attempts)
    return "failed"


def drain(db: sqlite3.Connection, *, source: str, destinations: Iterable[Destination], ui_base_url: str | None, zone: str,
          include_bean: bool, now: str, opener=OPENER) -> dict[str, int]:
    counts: Counter[str] = Counter({"sent": 0, "retry": 0, "failed": 0, "cancelled": 0})
    current = parse_iso_datetime(now)
    by_fingerprint = {destination.fingerprint: destination for destination in destinations}
    fingerprints = json.dumps(list(by_fingerprint))
    counts["cancelled"] = db.execute(
        """UPDATE notification_outbox SET status = 'cancelled',
                  last_error = CASE WHEN created_at <= :cutoff THEN 'expired' ELSE 'superseded' END
           WHERE source_instance = :source AND status = 'pending'
             AND (created_at <= :cutoff OR fingerprint NOT IN (SELECT value FROM json_each(:active)))""",
        {"source": source, "active": fingerprints, "cutoff": to_utc_iso(current - EXPIRY)},
    ).rowcount
    zone_info = ZoneInfo(zone)
    due = db.execute("""SELECT * FROM notification_outbox WHERE source_instance = ? AND status = 'pending'
                         AND next_attempt_at <= ? AND fingerprint IN (SELECT value FROM json_each(?))
                         ORDER BY created_at, id""", (source, now, fingerprints)).fetchall()
    for row in due:
        outcome = _send_row(db, row, by_fingerprint[row["fingerprint"]], zone=zone_info,
                            include_bean=include_bean, ui_base_url=ui_base_url, now=now, current=current,
                            opener=opener)
        counts[outcome] += 1
    return dict(counts)


def health(db: sqlite3.Connection, source: str, destinations: Iterable[Destination]) -> dict[str, Any]:
    enabled = {destination.channel for destination in destinations}
    totals = dict(db.execute("SELECT status, count(*) FROM notification_outbox WHERE source_instance = ? "
                             "GROUP BY status", (source,)))
    last_error = db.execute("SELECT last_error FROM notification_outbox WHERE source_instance = ? "
                            "AND last_error IS NOT NULL ORDER BY id DESC LIMIT 1", (source,)).fetchone()
    return {
        "baseline_established": has_baseline(db, source),
        "channels": [{"channel": channel, "enabled": channel in enabled} for channel in CHANNELS],
        "outbox": {status: totals.get(status, 0) for status in STATUSES},
        "last_error": last_error[0] if last_error else None,
    }
