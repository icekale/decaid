from __future__ import annotations

import concurrent.futures
import hashlib
import ipaddress
import threading
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

from .client import DecaidClient, DecaidClientError

DEFAULT_DISCOVERY_PORT = 8080
DEFAULT_DISCOVERY_TIMEOUT = 0.5
DEFAULT_DISCOVERY_WORKERS = 32
MAX_DISCOVERY_HOSTS = 4096


@dataclass(frozen=True)
class DiscoveryCandidate:
    url: str
    info: dict[str, Any]


@dataclass(frozen=True)
class DiscoveryResult:
    status: str
    checked_at: str
    candidates: tuple[DiscoveryCandidate, ...] = ()
    selected: DiscoveryCandidate | None = None
    error: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "checked_at": self.checked_at,
            "candidates": [candidate.url for candidate in self.candidates],
            "selected_url": self.selected.url if self.selected else None,
            "selected_info": self.selected.info if self.selected else None,
            "error": self.error,
        }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_subnets(value: str | Iterable[str] | None) -> tuple[ipaddress._BaseNetwork, ...]:
    if value is None:
        return ()
    raw_values = value.split(",") if isinstance(value, str) else value
    networks: list[ipaddress._BaseNetwork] = []
    for raw in raw_values:
        text = str(raw).strip()
        if not text:
            continue
        try:
            network = ipaddress.ip_network(text, strict=False)
        except ValueError as exc:
            raise ValueError(f"invalid discovery subnet: {text}") from exc
        if not (network.is_private or network.is_loopback or network.is_link_local):
            raise ValueError(f"discovery subnet must be private: {text}")
        if network.version != 4:
            raise ValueError(f"discovery subnet must use IPv4: {text}")
        networks.append(network)
    hosts = sum(network.num_addresses - (2 if network.version == 4 and network.prefixlen < 31 else 0) for network in networks)
    if hosts > MAX_DISCOVERY_HOSTS:
        raise ValueError(f"discovery subnets contain more than {MAX_DISCOVERY_HOSTS} hosts")
    return tuple(networks)


def source_instance_for_url(prefix: str, url: str) -> str:
    digest = hashlib.sha256(url.encode("ascii")).hexdigest()[:12]
    safe_prefix = "".join(char if char.isalnum() or char in "._-" else "-" for char in prefix).strip("-") or "decaid"
    return f"{safe_prefix}-{digest}"


def _identity(client: DecaidClient) -> dict[str, Any]:
    manifest = client._get_manifest()
    if not isinstance(manifest, dict) or manifest.get("api") != "v1":
        raise DecaidClientError("candidate manifest is not Decaid API v1")
    docs = manifest.get("docs")
    if not isinstance(docs, dict) or not isinstance(docs.get("port"), int):
        raise DecaidClientError("candidate manifest is missing Decaid documentation metadata")
    info = client._get_info()
    if not isinstance(info, dict) or not isinstance(info.get("fullVersion"), str):
        raise DecaidClientError("candidate info is not Decaid build information")
    return {"version": info.get("version"), "fullVersion": info["fullVersion"], "localIp": info.get("localIp")}


def _probe(host: str, port: int, timeout: float) -> DiscoveryCandidate | None:
    url = f"http://{host}:{port}"
    try:
        client = DecaidClient(url, timeout=timeout, max_retries=0, backoff_seconds=0)
        return DiscoveryCandidate(url=url, info=_identity(client))
    except (DecaidClientError, OSError, ValueError):
        return None


def discover(
    subnets: Iterable[ipaddress._BaseNetwork],
    *,
    port: int = DEFAULT_DISCOVERY_PORT,
    timeout: float = DEFAULT_DISCOVERY_TIMEOUT,
    max_workers: int = DEFAULT_DISCOVERY_WORKERS,
) -> DiscoveryResult:
    hosts = [str(host) for network in subnets for host in network.hosts()]
    checked_at = _now()
    if not hosts:
        return DiscoveryResult("disabled", checked_at, error="no discovery subnet configured")
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(hosts)))) as executor:
        found = list(executor.map(lambda host: _probe(host, port, timeout), hosts))
    candidates = tuple(sorted((candidate for candidate in found if candidate), key=lambda item: item.url))
    if len(candidates) == 1:
        return DiscoveryResult("selected", checked_at, candidates, candidates[0])
    if not candidates:
        return DiscoveryResult("none", checked_at, (), error="no Decaid service found")
    return DiscoveryResult("multiple", checked_at, candidates, error="multiple Decaid services found")
