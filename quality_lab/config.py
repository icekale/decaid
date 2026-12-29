from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_SOURCE_ID = "decaid-local"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
DEFAULT_DB = "quality_lab/data/quality_lab.sqlite3"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    source_id: str = DEFAULT_SOURCE_ID
    db_path: Path = Path(DEFAULT_DB)
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    sync_interval_seconds: int = 0
    base_url: str | None = None
    api_token: str | None = field(default=None, repr=False)
    discovery_subnets: tuple[str, ...] = ()
    discovery_port: int = 8080
    discovery_timeout_seconds: float = 0.5
    incremental_interval_seconds: int = 0
    timezone: str = "Asia/Shanghai"


def validate_api_token(token: str | None) -> str | None:
    if token is None or token == "":
        return None
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in token):
        raise ConfigError("DECAID_API_TOKEN must not contain control characters")
    if token != token.strip():
        raise ConfigError("DECAID_API_TOKEN must not have leading or trailing whitespace")
    return token


def parse_port(value: str | int | None) -> int:
    if value is None or value == "":
        return DEFAULT_PORT
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError("QUALITY_LAB_PORT must be an integer between 1 and 65535") from exc
    if port < 1 or port > 65535:
        raise ConfigError("QUALITY_LAB_PORT must be an integer between 1 and 65535")
    return port


def parse_timeout(value: str | float | None) -> float:
    if value is None or value == "":
        return 0.5
    try:
        timeout = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError("QUALITY_LAB_DISCOVERY_TIMEOUT_SECONDS must be a number") from exc
    if timeout <= 0 or timeout > 30:
        raise ConfigError("QUALITY_LAB_DISCOVERY_TIMEOUT_SECONDS must be between 0 and 30")
    return timeout


def _interval(env: Mapping[str, str], name: str) -> int:
    try:
        interval = int(env.get(name, "0"))
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc
    if not 0 <= interval <= 2**31 - 1:
        raise ConfigError(f"{name} is out of range")
    return interval


def load_config(
    environ: Mapping[str, str] | None = None,
    *,
    base_url: str | None = None,
    host: str | None = None,
    port: str | int | None = None,
    db_path: str | Path | None = None,
) -> Config:
    env = os.environ if environ is None else environ
    source_id = env.get("QUALITY_LAB_SOURCE_ID", DEFAULT_SOURCE_ID)
    if not source_id or not source_id.strip():
        raise ConfigError("QUALITY_LAB_SOURCE_ID must not be empty")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in source_id):
        raise ConfigError("QUALITY_LAB_SOURCE_ID must not contain control characters")

    resolved_base_url = base_url if base_url is not None else env.get("DECAID_BASE_URL")
    if resolved_base_url is not None:
        resolved_base_url = resolved_base_url.strip() or None

    resolved_db = db_path if db_path is not None else env.get("QUALITY_LAB_DB", DEFAULT_DB)
    if not str(resolved_db).strip():
        raise ConfigError("QUALITY_LAB_DB must not be empty")

    resolved_host = host if host is not None else env.get("QUALITY_LAB_HOST", DEFAULT_HOST)
    if not resolved_host.strip():
        raise ConfigError("QUALITY_LAB_HOST must not be empty")

    resolved_port = parse_port(port if port is not None else env.get("QUALITY_LAB_PORT"))
    raw_subnets = env.get("QUALITY_LAB_DISCOVERY_SUBNETS", "")
    if isinstance(raw_subnets, str):
        discovery_subnets = tuple(item.strip() for item in raw_subnets.split(",") if item.strip())
    else:
        discovery_subnets = ()
    if discovery_subnets:
        from .discovery import parse_subnets

        try:
            discovery_subnets = tuple(str(network) for network in parse_subnets(discovery_subnets))
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
    discovery_port = parse_port(env.get("QUALITY_LAB_DISCOVERY_PORT", "8080"))
    timezone = env.get("QUALITY_LAB_TIMEZONE", "Asia/Shanghai")
    try:
        ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ConfigError("Check the IANA name in QUALITY_LAB_TIMEZONE and install tzdata if missing") from exc

    return Config(
        timezone=timezone,
        source_id=source_id,
        db_path=Path(resolved_db).expanduser(),
        host=resolved_host,
        port=resolved_port,
        sync_interval_seconds=_interval(env, "QUALITY_LAB_SYNC_INTERVAL_SECONDS"),
        incremental_interval_seconds=_interval(env, "QUALITY_LAB_INCREMENTAL_INTERVAL_SECONDS"),
        base_url=resolved_base_url,
        api_token=validate_api_token(env.get("DECAID_API_TOKEN")),
        discovery_subnets=discovery_subnets,
        discovery_port=discovery_port,
        discovery_timeout_seconds=parse_timeout(env.get("QUALITY_LAB_DISCOVERY_TIMEOUT_SECONDS")),
    )
