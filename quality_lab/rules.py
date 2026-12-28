from __future__ import annotations

import math
from typing import Any

from .features import ESTIMATED_VOLUME_DISCLAIMER

RULE_SCHEMA_VERSION = 1
RULE_VERSION = "telemetry-rules-v2"
DATA_COMPLETENESS_THRESHOLD = 0.8
SETPOINT_COVERAGE_THRESHOLD = 0.8
PROCESS_CONSISTENCY_DISCLAIMER = (
    "Telemetry-only setpoint-tracking subscore derived from elapsed measurements and profile "
    "frames. It is not TDS, extraction yield, flavor, or overall espresso quality."
)


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    try:
        total = math.fsum(values)
    except (OverflowError, ValueError):
        return None
    result = total / len(values)
    return result if math.isfinite(result) else None


def find_missing_data_reasons(features: dict[str, Any]) -> list[str]:
    reasons: list[str] = list(features.get("issues", []))
    added: set[str] = set(reasons)

    def add(reason: str) -> None:
        if reason not in added:
            reasons.append(reason)
            added.add(reason)

    if features.get("duration_seconds") is None:
        add("duration_unavailable")
    series = features.get("series", {})
    for name in ("flow", "pressure", "group_temperature", "mix_temperature"):
        summary = series.get(name, {})
        if summary.get("valid_count", 0) == 0:
            add(f"{name}_unavailable")
        if summary.get("statistics_available") is False:
            add(f"{name}_statistics_unavailable")
    scale = features.get("scale", {})
    if not scale.get("available"):
        add("scale_unavailable")
    estimated_volume = features.get("estimated_volume", {})
    if not estimated_volume.get("available"):
        add("estimated_volume_unavailable")
    profile = features.get("profile", {})
    if not profile.get("available"):
        add("profile_steps_unavailable")
    else:
        adherence = profile.get("adherence", {})
        if not adherence.get("available"):
            add("profile_adherence_unavailable")
    outcome = features.get("outcome", {})
    if outcome.get("actual_yield", {}).get("value") is None:
        add("actual_yield_unavailable")
    if outcome.get("actual_dose_weight", {}).get("value") is None:
        add("actual_dose_weight_unavailable")
    return reasons


def evaluate(features: dict[str, Any]) -> dict[str, Any]:
    frame_count = features.get("frame_count", 0)
    timestamp_integrity = features.get("timestamp_integrity", {})
    series = features.get("series", {})
    scale = features.get("scale", {})
    profile = features.get("profile", {})
    adherence = profile.get("adherence", {})
    target_tracking = features.get("target_tracking", {})
    estimated_volume = features.get("estimated_volume", {})
    outcome = features.get("outcome", {})

    coverage_components = {
        "timestamps": timestamp_integrity.get("coverage_ratio"),
        "flow": series.get("flow", {}).get("coverage_ratio"),
        "pressure": series.get("pressure", {}).get("coverage_ratio"),
        "group_temperature": series.get("group_temperature", {}).get("coverage_ratio"),
    }
    available_coverages = [value for value in coverage_components.values() if value is not None]
    completeness_score = _mean(available_coverages)
    duration_available = features.get("duration_seconds") is not None
    data_completeness_ok = (
        completeness_score is not None
        and completeness_score >= DATA_COMPLETENESS_THRESHOLD
        and duration_available
        and frame_count >= 2
    )
    data_completeness = {
        "available": completeness_score is not None,
        "score": completeness_score,
        "threshold": DATA_COMPLETENESS_THRESHOLD,
        "complete": data_completeness_ok,
        "frame_count": frame_count,
        "valid_frame_count": features.get("valid_frame_count"),
        "duration_seconds": features.get("duration_seconds"),
        "duration_available": duration_available,
        "components": coverage_components,
        "scale_coverage_ratio": scale.get("coverage_ratio"),
        "profile_frame_coverage_ratio": profile.get("frame_legality", {}).get(
            "coverage_ratio"
        ),
    }

    adherence_available = bool(adherence.get("available")) and adherence.get("fit_score") is not None
    profile_adherence = {
        "available": adherence_available,
        "fit_score": adherence.get("fit_score") if adherence_available else None,
        "coverage_ratio": adherence.get("coverage_ratio"),
        "compared_count": adherence.get("compared_count"),
        "frame_count": frame_count,
        "pressure": adherence.get("pressure"),
        "flow": adherence.get("flow"),
        "method": adherence.get("method"),
        "fit_score_method": adherence.get("fit_score_method"),
    }

    reasons = find_missing_data_reasons(features)
    enough_comparisons = (
        (adherence.get("coverage_ratio") or 0) >= SETPOINT_COVERAGE_THRESHOLD
        and adherence.get("compared_count", 0) >= 2
    )
    if not enough_comparisons:
        reasons.append("insufficient_setpoint_coverage")
    if not data_completeness_ok:
        reasons.append("insufficient_data_completeness")
    process_consistency_available = data_completeness_ok and enough_comparisons and adherence_available
    process_consistency = {
        "available": process_consistency_available,
        "subscore": adherence.get("fit_score") if process_consistency_available else None,
        "coverage_ratio": adherence.get("coverage_ratio"),
        "coverage_threshold": SETPOINT_COVERAGE_THRESHOLD,
        "basis": "profile_setpoint_adherence",
        "components": {
            "profile_adherence_fit_score": adherence.get("fit_score")
            if process_consistency_available
            else None,
            "pressure_fit_score": adherence.get("pressure", {}).get("fit_score")
            if process_consistency_available
            else None,
            "flow_fit_score": adherence.get("flow", {}).get("fit_score")
            if process_consistency_available
            else None,
        },
        "disclaimer": PROCESS_CONSISTENCY_DISCLAIMER,
        "is_extraction_quality": False,
    }

    yield_tracking = target_tracking.get("yield", {})
    dose_tracking = target_tracking.get("dose", {})
    flags = {
        "data_completeness": data_completeness_ok,
        "profile_adherence_available": profile_adherence["available"],
        "process_consistency_available": process_consistency_available,
        "target_tracking_available": bool(target_tracking.get("available")),
        "scale_data_available": bool(scale.get("available")),
        "estimated_volume_available": bool(estimated_volume.get("available")),
        "actual_yield_available": outcome.get("actual_yield", {}).get("value") is not None,
    }
    return {
        "schema_version": RULE_SCHEMA_VERSION,
        "rule_version": RULE_VERSION,
        "extractor_version": features.get("extractor_version"),
        "flags": flags,
        "data_completeness": data_completeness,
        "profile_adherence": profile_adherence,
        "process_consistency": process_consistency,
        "target_tracking": {
            "available": bool(target_tracking.get("available")),
            "yield": yield_tracking,
            "dose": dose_tracking,
        },
        "estimated_volume": {
            "available": bool(estimated_volume.get("available")),
            "estimated": True,
            "is_yield": False,
            "value": estimated_volume.get("value"),
            "unit": estimated_volume.get("unit"),
            "source": estimated_volume.get("source"),
            "disclaimer": ESTIMATED_VOLUME_DISCLAIMER,
        },
        "outcome": {
            "actual_yield": outcome.get("actual_yield"),
            "actual_dose_weight": outcome.get("actual_dose_weight"),
        },
        "missing_data_reasons": reasons,
        "notes": [
            "Estimated volume is machine-side flow volume, not measured beverage yield.",
            "Process consistency is a telemetry setpoint-tracking subscore, not TDS, EY, flavor, or overall extraction quality.",
        ],
    }
