from __future__ import annotations

import hashlib
import json
import math
from typing import Any


class SourceDataError(ValueError):
    pass


_TARGET_KEYS = ("targetDoseWeight", "targetYield", "targetWaterVolume")


def _reject_constant(token: str) -> None:
    raise ValueError(f"non-finite JSON number is not allowed: {token}")


def _parse_finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number is not allowed")
    return value


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def strict_json_loads(raw: bytes | str | bytearray) -> Any:
    if isinstance(raw, (bytes, bytearray)):
        try:
            text = bytes(raw).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SourceDataError("source response is not valid UTF-8") from exc
    elif isinstance(raw, str):
        text = raw
    else:
        raise SourceDataError("source JSON must be text or bytes")
    try:
        parsed = json.loads(
            text,
            parse_constant=_reject_constant,
            parse_float=_parse_finite_float,
            object_pairs_hook=_object_without_duplicates,
        )
        if "\\u" in text:
            canonical_json(parsed).encode("utf-8")
        return parsed
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise SourceDataError(f"invalid source JSON: {exc}") from exc


def canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise SourceDataError(f"value cannot be canonicalized as JSON: {exc}") from exc


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def shot_id_from_shot(shot: Any) -> str:
    if not isinstance(shot, dict):
        raise SourceDataError("source shot must be a JSON object")
    shot_id = shot.get("id")
    if not isinstance(shot_id, str) or not shot_id:
        raise SourceDataError("source shot is missing a non-empty string id")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in shot_id):
        raise SourceDataError("source shot id contains control characters")
    return shot_id


def canonical_shot_hash(shot: dict[str, Any]) -> tuple[str, str]:
    shot_id_from_shot(shot)
    canonical = canonical_json(shot)
    return canonical, sha256_hex(canonical)


def feature_input_payload(shot: dict[str, Any]) -> dict[str, Any]:
    workflow = shot.get("workflow")
    profile = None
    targets = None
    if isinstance(workflow, dict):
        profile = workflow.get("profile")
        context = workflow.get("context")
        if isinstance(context, dict):
            targets = {key: context[key] for key in _TARGET_KEYS if key in context}
    return {
        "schema": 1,
        "measurements": shot.get("measurements"),
        "profile": profile,
        "machine": workflow.get("machine") if isinstance(workflow, dict) else None,
        "targets": targets,
        "stopReason": shot.get("stopReason"),
    }


def feature_input_hash(shot: dict[str, Any]) -> str:
    return sha256_hex(canonical_json(feature_input_payload(shot)))
