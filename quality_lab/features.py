from __future__ import annotations

import copy
import math
from datetime import datetime
from typing import Any

from .time_utils import parse_iso_datetime

FEATURE_SCHEMA_VERSION = 1
EXTRACTOR_VERSION = "telemetry-extractor-v2"
ESTIMATED_VOLUME_DISCLAIMER = (
    "Estimated machine-side water volume derived from flow/volume telemetry; "
    "it is an estimate, not measured beverage yield."
)
ACTUAL_DOSE_CAVEAT = (
    "Decaid may auto-populate annotations.actualDoseWeight from the workflow target dose; "
    "this value is an annotation, not a measured dose, and targetDoseWeight is never used as actual dose."
)

_UNITS = {
    "duration_seconds": "s",
    "sample_interval_stats": "s",
    "flow": "mL/s",
    "pressure": "bar",
    "group_temperature": "degC",
    "mix_temperature": "degC",
    "scale.weight": "g",
    "scale.weight_flow": "g/s",
    "estimated_volume": "mL",
    "actual_yield": "g",
    "actual_dose_weight": "g",
    "target_dose_weight": "g",
    "target_yield": "g",
    "target_water_volume": "mL",
}
_SERIES_SPECS = (
    ("flow", "flow", "mL/s"),
    ("pressure", "pressure", "bar"),
    ("group_temperature", "groupTemperature", "degC"),
    ("mix_temperature", "mixTemperature", "degC"),
)


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _safe_div(numerator: float, denominator: float) -> float | None:
    try:
        result = numerator / denominator
    except (ZeroDivisionError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _safe_difference(left: float, right: float) -> float | None:
    try:
        result = left - right
    except OverflowError:
        return None
    return result if math.isfinite(result) else None


def _median(values: list[float]) -> float | None:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    try:
        result = math.fsum((ordered[middle - 1], ordered[middle])) / 2.0
    except OverflowError:
        return None
    return result if math.isfinite(result) else None


def _statistics(values: list[float]) -> dict[str, Any]:
    count = len(values)
    mean: float | None = None
    stddev: float | None = None
    if count:
        try:
            candidate = math.fsum(values) / count
            if math.isfinite(candidate):
                mean = candidate
        except (OverflowError, ValueError):
            mean = None
        if mean is not None:
            try:
                variance = math.fsum((value - mean) ** 2 for value in values) / count
                if math.isfinite(variance) and variance >= 0:
                    stddev = math.sqrt(variance)
            except (OverflowError, ValueError):
                stddev = None
    return {
        "mean": mean,
        "max": max(values) if count else None,
        "min": min(values) if count else None,
        "stddev": stddev,
        "median": _median(values) if count else None,
    }


def _series_summary(
    frames: list[Any], machine_key: str, unit: str, source_field: str
) -> tuple[dict[str, Any], list[tuple[int, float]]]:
    indexed_values: list[tuple[int, float]] = []
    missing = 0
    invalid = 0
    for index, frame in enumerate(frames):
        machine = frame.get("machine") if isinstance(frame, dict) else None
        if not isinstance(machine, dict) or machine_key not in machine or machine[machine_key] is None:
            missing += 1
            continue
        number = _finite_number(machine[machine_key])
        if number is None:
            invalid += 1
            continue
        indexed_values.append((index, number))
    values = [value for _, value in indexed_values]
    total = len(frames)
    summary: dict[str, Any] = {
        "unit": unit,
        "source_field": source_field,
        "valid_count": len(values),
        "missing_count": missing,
        "invalid_count": invalid,
        "total_count": total,
        "coverage_ratio": _safe_div(len(values), total) if total else None,
    }
    stats = _statistics(values)
    summary.update(stats)
    summary["statistics_available"] = len(values) > 0 and all(
        stats[key] is not None for key in ("mean", "stddev")
    )
    return summary, indexed_values


def _volume_summary(frames: list[Any]) -> dict[str, Any]:
    values: list[tuple[int, float]] = []
    missing = 0
    invalid = 0
    for index, frame in enumerate(frames):
        if not isinstance(frame, dict) or "volume" not in frame or frame["volume"] is None:
            missing += 1
            continue
        number = _finite_number(frame["volume"])
        if number is None or number < 0:
            invalid += 1
            continue
        values.append((index, number))
    total = len(frames)
    return {
        "unit": "mL",
        "source_field": "volume",
        "valid_count": len(values),
        "missing_count": missing,
        "invalid_count": invalid,
        "total_count": total,
        "coverage_ratio": _safe_div(len(values), total) if total else None,
        "_values": values,
    }


def _counter_is_valid(values: list[tuple[int, float]]) -> bool:
    return all(values[i][1] >= values[i - 1][1] for i in range(1, len(values)))


def _flow_integration(
    deltas: list[float | None], flow_by_index: dict[int, float]
) -> tuple[float | None, int, float | None]:
    volumes = []
    covered = []
    for index, seconds in enumerate(deltas):
        if seconds is None or seconds <= 0:
            continue
        if index not in flow_by_index or index + 1 not in flow_by_index:
            continue
        area = (flow_by_index[index] + flow_by_index[index + 1]) * 0.5 * seconds
        if not math.isfinite(area):
            return None, 0, None
        volumes.append(area)
        covered.append(seconds)
    if not volumes:
        return None, 0, None
    try:
        return math.fsum(volumes), len(volumes), math.fsum(covered)
    except OverflowError:
        return None, 0, None


def _frame_timestamps(
    frames: list[Any],
) -> tuple[dict[int, datetime], dict[str, int], list[float | None]]:
    valid: dict[int, datetime] = {}
    missing = 0
    invalid = 0
    for index, frame in enumerate(frames):
        machine = frame.get("machine") if isinstance(frame, dict) else None
        if not isinstance(machine, dict) or machine.get("timestamp") is None:
            missing += 1
            continue
        parsed = parse_iso_datetime(machine["timestamp"])
        if parsed is None:
            invalid += 1
        else:
            valid[index] = parsed
    deltas = []
    for index in range(1, len(frames)):
        previous = valid.get(index - 1)
        current = valid.get(index)
        if previous is None or current is None or previous.tzinfo != current.tzinfo:
            deltas.append(None)
        else:
            deltas.append((current - previous).total_seconds())
    return valid, {"missing_count": missing, "invalid_count": invalid}, deltas


def _interval_summary(deltas: list[float | None], frame_count: int) -> tuple[dict[str, Any], list[str]]:
    issues: list[str] = []
    positive: list[float] = []
    zero_count = 0
    negative_count = 0
    unavailable_count = 0
    for seconds in deltas:
        if seconds is None:
            unavailable_count += 1
        elif seconds > 0:
            positive.append(seconds)
        elif seconds == 0:
            zero_count += 1
        else:
            negative_count += 1
    stats = _statistics(positive)
    pair_count = len(deltas)
    summary: dict[str, Any] = {
        "unit": "s",
        "pair_count": pair_count,
        "positive_count": len(positive),
        "zero_count": zero_count,
        "negative_count": negative_count,
        "uncomputable_count": unavailable_count,
        "coverage_ratio": _safe_div(len(positive), frame_count - 1) if frame_count > 1 else None,
        "mean": stats["mean"],
        "max": stats["max"],
        "min": stats["min"],
        "stddev": stats["stddev"],
        "median": stats["median"],
        "statistics_available": bool(positive) and all(
            stats[key] is not None for key in ("mean", "stddev")
        ),
    }
    if len(positive) and stats["mean"] is None:
        issues.append("sample_interval_statistics_overflow")
    return summary, issues


def _profile_steps(profile: Any) -> tuple[list[Any] | None, int]:
    if not isinstance(profile, dict):
        return None, 0
    steps = profile.get("steps")
    if not isinstance(steps, list):
        return None, 0
    return steps, len(steps)


def _phase(frame: Any) -> str | None:
    machine = frame.get("machine") if isinstance(frame, dict) else None
    state = machine.get("state") if isinstance(machine, dict) else None
    if not isinstance(state, dict) or state.get("state") != "espresso":
        return None
    substate = state.get("substate")
    return substate if substate in ("preinfusion", "pouring") else None


def _phase_summary(
    frames: list[Any], deltas: list[float | None], duration: float | None
) -> dict[str, Any]:
    observed: dict[str, list[float]] = {"preinfusion": [], "pouring": []}
    if duration is not None:
        for index, seconds in enumerate(deltas):
            phase = _phase(frames[index])
            if phase and seconds is not None:
                observed[phase].append(seconds)
    covered = math.fsum(seconds for intervals in observed.values() for seconds in intervals)
    return {
        "source": "machine.state.substate",
        "unit": "s",
        "preinfusion_seconds": math.fsum(observed["preinfusion"]) if observed["preinfusion"] else None,
        "pouring_seconds": math.fsum(observed["pouring"]) if observed["pouring"] else None,
        "coverage_ratio": min(1.0, covered / duration) if duration else None,
    }


def _profile_features(
    frames: list[Any],
    profile: Any,
) -> dict[str, Any]:
    steps, step_count = _profile_steps(profile)
    title = profile.get("title") if isinstance(profile, dict) and isinstance(profile.get("title"), str) else None
    beverage_type = (
        profile.get("beverage_type")
        if isinstance(profile, dict) and isinstance(profile.get("beverage_type"), str)
        else None
    )
    profile_available = steps is not None and step_count > 0
    frame_count = len(frames)
    pumps = [step.get("pump") if isinstance(step, dict) else None for step in steps or []]

    observed = 0
    legal_count = 0
    missing = 0
    invalid_type = 0
    out_of_range = 0
    legal_frames: list[tuple[int, int]] = []
    for index, frame in enumerate(frames):
        machine = frame.get("machine") if isinstance(frame, dict) else None
        if not isinstance(machine, dict) or "profileFrame" not in machine or machine["profileFrame"] is None:
            if profile_available:
                missing += 1
            continue
        observed += 1
        raw_frame = machine["profileFrame"]
        if isinstance(raw_frame, bool) or not isinstance(raw_frame, int):
            if profile_available:
                invalid_type += 1
            continue
        if not profile_available:
            continue
        if raw_frame < 0 or raw_frame >= step_count:
            out_of_range += 1
            continue
        legal_count += 1
        legal_frames.append((index, raw_frame))

    errors: dict[str, list[float]] = {"pressure": [], "flow": []}
    normalized: dict[str, list[float]] = {"pressure": [], "flow": []}
    eligible = {"pressure": 0, "flow": 0}
    jumps = 0
    previous_step = None
    for index, step_index in legal_frames:
        if previous_step is not None and step_index - previous_step not in (0, 1):
            jumps += 1
        previous_step = step_index
        pump = pumps[step_index]
        if pump not in ("pressure", "flow") or _phase(frames[index]) is None:
            continue
        eligible[pump] += 1
        machine = frames[index]["machine"]
        target_key = "targetPressure" if pump == "pressure" else "targetFlow"
        measured = _finite_number(machine.get(pump))
        target = _finite_number(machine.get(target_key))
        if measured is None or target is None or target < 0:
            continue
        error = _safe_difference(measured, target)
        if error is not None:
            errors[pump].append(error)
            normalized[pump].append(abs(error) / max(abs(target), 1.0))

    def channel(name: str, unit: str) -> dict[str, Any]:
        count = len(errors[name])
        return {
            "unit": unit,
            "target_eligible_count": eligible[name],
            "compared_count": count,
            "coverage_ratio": _safe_div(count, frame_count),
            "fit_score": _fit_score(normalized[name]),
            **_error_metrics(errors[name]),
        }

    normalized_errors = normalized["pressure"] + normalized["flow"]
    combined_count = len(normalized_errors)
    combined_coverage = _safe_div(combined_count, frame_count)
    combined_score = _fit_score(normalized_errors)

    return {
        "available": profile_available,
        "title": title,
        "beverage_type": beverage_type,
        "step_count": step_count,
        "steps_with_known_pump": sum(pump in ("pressure", "flow") for pump in pumps),
        "frame_legality": {
            "available": profile_available,
            "observed_count": observed,
            "legal_count": legal_count if profile_available else 0,
            "missing_count": missing if profile_available else 0,
            "invalid_type_count": invalid_type if profile_available else 0,
            "out_of_range_count": out_of_range if profile_available else 0,
            "jump_count": jumps,
            "coverage_ratio": _safe_div(legal_count, frame_count)
            if profile_available and frame_count
            else None,
            "complete": profile_available and frame_count > 0 and legal_count == frame_count,
        },
        "adherence": {
            "available": combined_count > 0,
            "method": (
                "Compare the recorded machine targetPressure or targetFlow with the corresponding "
                "measurement for the active pump on legal preinfusion and pouring frames."
            ),
            "frame_count": frame_count,
            "compared_count": combined_count,
            "coverage_ratio": combined_coverage,
            "fit_score": combined_score,
            "fit_score_method": (
                "clamped 1 - mean(abs(measured - target) / max(abs(target), floor)) over "
                "compared frames; floors are 1.0 bar for pressure and 1.0 mL/s for flow"
            ),
            "pressure": channel("pressure", "bar"),
            "flow": channel("flow", "mL/s"),
        },
    }


def _fit_score(normalized_errors: list[float]) -> float | None:
    if not normalized_errors:
        return None
    try:
        mean_normalized = math.fsum(normalized_errors) / len(normalized_errors)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(mean_normalized):
        return None
    return round(max(0.0, min(1.0, 1.0 - mean_normalized)), 6)


def _error_metrics(errors: list[float]) -> dict[str, Any]:
    if not errors:
        return {
            "mae": None,
            "max_abs_error": None,
            "mean_signed_error": None,
            "rmse": None,
            "metrics_available": False,
        }
    try:
        abs_errors = [abs(error) for error in errors]
        mean_abs = math.fsum(abs_errors) / len(errors)
        mean_signed = math.fsum(errors) / len(errors)
        squares = [error * error for error in errors]
        mean_square = math.fsum(squares) / len(errors)
        rmse = math.sqrt(mean_square)
    except (OverflowError, ValueError):
        return {
            "mae": None,
            "max_abs_error": max(abs(error) for error in errors),
            "mean_signed_error": None,
            "rmse": None,
            "metrics_available": False,
        }
    if not all(math.isfinite(value) for value in (mean_abs, mean_signed, rmse)):
        return {
            "mae": None,
            "max_abs_error": max(abs(error) for error in errors),
            "mean_signed_error": None,
            "rmse": None,
            "metrics_available": False,
        }
    return {
        "mae": mean_abs,
        "max_abs_error": max(abs_errors),
        "mean_signed_error": mean_signed,
        "rmse": rmse,
        "metrics_available": True,
    }


def _target_entry(context: Any, key: str, unit: str) -> dict[str, Any]:
    source = f"workflow.context.{key}"
    if not isinstance(context, dict) or key not in context:
        return {
            "present": False,
            "value": None,
            "unit": unit,
            "valid": False,
            "source": source,
            "reason": "key_absent",
        }
    raw = context[key]
    if raw is None:
        return {
            "present": True,
            "value": None,
            "unit": unit,
            "valid": False,
            "source": source,
            "reason": "null",
        }
    number = _finite_number(raw)
    if number is None:
        return {
            "present": True,
            "value": None,
            "unit": unit,
            "valid": False,
            "source": source,
            "reason": "not_a_finite_number",
        }
    if number <= 0:
        return {
            "present": True,
            "value": number,
            "unit": unit,
            "valid": False,
            "source": source,
            "reason": "non_positive",
        }
    return {
        "present": True,
        "value": number,
        "unit": unit,
        "valid": True,
        "source": source,
        "reason": None,
    }


def _scale_age(scale: dict, machine_time: datetime | None) -> tuple[datetime | None, float | None]:
    stamp = parse_iso_datetime(scale.get("timestamp"))
    if stamp is None or machine_time is None or stamp.tzinfo != machine_time.tzinfo:
        return None, None
    return stamp, abs((machine_time - stamp).total_seconds())


def review_curve(shot: dict) -> tuple[list[dict], dict[str, int]]:
    frames = shot.get("measurements")
    if not isinstance(frames, list) or not frames:
        return [], {}
    timestamps, _, _ = _frame_timestamps(frames)
    if len({stamp.tzinfo for stamp in timestamps.values()}) > 1:
        return [], {"mixed_time_bases": len(frames)}
    skipped = {"missing_or_invalid": len(frames) - len(timestamps), "non_increasing": 0}
    workflow = shot.get("workflow")
    steps, count = _profile_steps(workflow.get("profile") if isinstance(workflow, dict) else None)
    points = []
    first = next(iter(timestamps.values()), None)
    previous = None
    gap = False
    for index, stamp in timestamps.items():
        if previous is not None and index != previous + 1:
            gap = True
        if previous is not None and stamp <= timestamps[previous]:
            skipped["non_increasing"] += 1
            if stamp == timestamps[previous]:
                previous = index
            else:
                gap = True
            continue
        frame = frames[index]
        machine = frame["machine"]
        scale = frame.get("scale")
        if not isinstance(scale, dict):
            scale = {}
        _, age = _scale_age(scale, timestamps[index])
        if age is None or age >= 2:
            scale = {}
        step = machine.get("profileFrame")
        phase = _phase(frame)
        point = {
            "time": (stamp - first).total_seconds(),
            "break_before": gap,
            "phase": phase,
            "target_pressure": None,
            "target_flow": None,
            "weight": _finite_number(scale.get("weight")),
            "weight_flow": _finite_number(scale.get("weightFlow")),
            **{name: _finite_number(machine.get(key)) for name, key, _ in _SERIES_SPECS},
        }
        if phase and steps and type(step) is int and 0 <= step < count and isinstance(steps[step], dict):
            pump = steps[step].get("pump")
            if pump in ("pressure", "flow"):
                target = _finite_number(machine.get("target" + pump.title()))
                if target is not None and target >= 0:
                    point["target_" + pump] = target
        points.append(point)
        gap = False
        previous = index
    return points if len(points) >= 2 else [], {key: count for key, count in skipped.items() if count}


def _scale_features(
    frames: list[Any], timestamps: dict[int, datetime], issues: list[str]
) -> dict[str, Any]:
    frame_count = len(frames)
    samples: dict[datetime, dict[str, Any]] = {}
    ages: list[float] = []
    missing = invalid = stale = 0
    interrupted = False
    for index, frame in enumerate(frames):
        scale = frame.get("scale") if isinstance(frame, dict) else None
        if scale is None:
            missing += 1
            if samples:
                interrupted = True
            continue
        if not isinstance(scale, dict) or all(
            _finite_number(scale.get(key)) is None for key in ("weight", "weightFlow")
        ):
            invalid += 1
            continue
        stamp, age = _scale_age(scale, timestamps.get(index))
        if stamp is None or age is None:
            invalid += 1
            continue
        if age >= 2.0:
            stale += 1
            continue
        ages.append(age)
        samples.setdefault(stamp, scale)

    def series(key: str, unit: str) -> dict[str, Any]:
        values = []
        absent = 0
        for sample in samples.values():
            if sample.get(key) is None:
                absent += 1
            elif (value := _finite_number(sample[key])) is not None:
                values.append(value)
        stats = _statistics(values)
        return {
            "unit": unit,
            "source_field": f"scale.{key}",
            "valid_count": len(values),
            "missing_count": absent,
            "invalid_count": len(samples) - len(values) - absent,
            "total_count": len(samples),
            "coverage_ratio": _safe_div(len(values), len(samples)),
            **stats,
            "statistics_available": stats["mean"] is not None and stats["stddev"] is not None,
        }

    weight = series("weight", "g")
    weight_flow = series("weightFlow", "g/s")
    if frame_count and not samples:
        issues.append("scale_unavailable")
    if invalid:
        issues.append("scale_invalid_data")
    if stale:
        issues.append("scale_stale")
    if interrupted:
        issues.append("scale_interrupted")
    for name, summary in (("weight", weight), ("weight_flow", weight_flow)):
        if summary["valid_count"] and not summary["statistics_available"]:
            issues.append(f"{name}_statistics_overflow")
    return {
        "available": bool(samples),
        "present_frames": len(ages),
        "missing_frames": missing,
        "invalid_frames": invalid,
        "stale_frames": stale,
        "duplicate_frames": len(ages) - len(samples),
        "unique_samples": len(samples),
        "max_age_seconds": max(ages, default=None),
        "coverage_ratio": _safe_div(len(ages), frame_count),
        "weight": weight,
        "weight_flow": weight_flow,
        "note": "Auxiliary readings grouped by scale timestamp. Yield comes from annotations.",
    }


def extract_telemetry(shot: dict[str, Any]) -> dict[str, Any]:
    measurements = shot.get("measurements") if isinstance(shot, dict) else None
    measurements_is_list = isinstance(measurements, list)
    frames: list[Any] = measurements if measurements_is_list else []
    frame_count = len(frames)
    valid_frame_count = sum(1 for frame in frames if isinstance(frame, dict))
    invalid_frame_count = frame_count - valid_frame_count
    issues: list[str] = []

    if isinstance(shot, dict) and "measurements" not in shot:
        issues.append("measurements_missing")
    elif shot is not None and measurements is None:
        issues.append("measurements_missing")
    elif not measurements_is_list and isinstance(shot, dict):
        issues.append("measurements_not_a_list")
    elif measurements_is_list and frame_count == 0:
        issues.append("empty_measurements")
    if invalid_frame_count:
        issues.append("invalid_measurement_frames")

    series: dict[str, Any] = {}
    flow_by_index: dict[int, float] = {}
    for name, machine_key, unit in _SERIES_SPECS:
        summary, indexed_values = _series_summary(frames, machine_key, unit, f"machine.{machine_key}")
        series[name] = summary
        if name == "flow":
            flow_by_index = dict(indexed_values)
        if frame_count and summary["valid_count"] == 0:
            issues.append(f"{name}_unavailable")
        if summary["valid_count"] and not summary["statistics_available"]:
            issues.append(f"{name}_statistics_overflow")

    timestamps, timestamp_counts, deltas = _frame_timestamps(frames)
    interval_summary, interval_issues = _interval_summary(deltas, frame_count)
    issues.extend(interval_issues)

    valid_timestamp_count = len(timestamps)
    duplicate_count = interval_summary["zero_count"]
    non_monotonic_count = interval_summary["negative_count"]
    span_seconds: float | None = None
    duration_seconds: float | None = None
    mixed_time_bases = len({stamp.tzinfo for stamp in timestamps.values()}) > 1
    if mixed_time_bases:
        issues.append("mixed_timestamp_offsets")
    elif valid_timestamp_count >= 2:
        ordered = list(timestamps.values())
        span_seconds = (max(ordered) - min(ordered)).total_seconds()
        if interval_summary["positive_count"] == frame_count - 1:
            duration_seconds = (ordered[-1] - ordered[0]).total_seconds()
    phases = _phase_summary(frames, deltas, duration_seconds)
    if duration_seconds is not None and phases["coverage_ratio"] < 1.0:
        issues.append("phase_coverage_incomplete")
    if timestamp_counts["missing_count"]:
        issues.append("timestamps_missing")
    if timestamp_counts["invalid_count"]:
        issues.append("timestamps_invalid")
    if duplicate_count:
        issues.append("duplicate_timestamps")
    if non_monotonic_count:
        issues.append("non_monotonic_timestamps")

    timestamp_integrity = {
        "total_count": frame_count,
        "valid_count": valid_timestamp_count,
        "missing_count": timestamp_counts["missing_count"],
        "invalid_count": timestamp_counts["invalid_count"],
        "coverage_ratio": _safe_div(valid_timestamp_count, frame_count) if frame_count else None,
        "duplicate_interval_count": duplicate_count,
        "non_monotonic_interval_count": non_monotonic_count,
        "monotonic": duration_seconds is not None if frame_count >= 2 else None,
        "span_seconds": span_seconds,
        "duration_available": duration_seconds is not None,
        "duration_semantics": "last_minus_first_with_strictly_increasing_timestamps",
    }
    if duration_seconds is None and frame_count:
        issues.append("duration_unavailable")

    scale_summary = _scale_features(frames, timestamps, issues)

    volume_summary = _volume_summary(frames)
    volume_values: list[tuple[int, float]] = volume_summary.pop("_values")
    counter_valid = bool(volume_values) and _counter_is_valid(volume_values)
    if volume_values and not counter_valid:
        issues.append("volume_counter_non_monotonic")
    estimated_volume: dict[str, Any] = {
        "value": None,
        "unit": "mL",
        "estimated": True,
        "is_yield": False,
        "available": False,
        "source": "unavailable",
        "source_frame_index": None,
        "source_is_last_frame": None,
        "valid_frames": volume_summary["valid_count"],
        "missing_frames": volume_summary["missing_count"],
        "invalid_frames": volume_summary["invalid_count"],
        "coverage_ratio": volume_summary["coverage_ratio"],
        "flow_integration_intervals": None,
        "flow_integration_seconds": None,
        "flow_integration_coverage_ratio": None,
        "disclaimer": ESTIMATED_VOLUME_DISCLAIMER,
    }
    if counter_valid:
        source_index, value = volume_values[-1]
        estimated_volume.update(
            {
                "value": value,
                "available": True,
                "source": "measurements[].volume",
                "source_frame_index": source_index,
                "source_is_last_frame": source_index == frame_count - 1,
            }
        )
    elif duration_seconds is not None:
        integral, used_intervals, covered_seconds = _flow_integration(deltas, flow_by_index)
        if used_intervals:
            estimated_volume["flow_integration_intervals"] = used_intervals
            if frame_count > 1:
                estimated_volume["flow_integration_coverage_ratio"] = _safe_div(
                    used_intervals, frame_count - 1
                )
        if integral is not None:
            estimated_volume.update(
                {
                    "value": integral,
                    "available": True,
                    "source": "flow_integration",
                }
            )
        estimated_volume["flow_integration_seconds"] = covered_seconds
    if not estimated_volume["available"]:
        issues.append("estimated_volume_unavailable")

    workflow = shot.get("workflow") if isinstance(shot, dict) and isinstance(shot.get("workflow"), dict) else None
    profile = workflow.get("profile") if isinstance(workflow, dict) else None
    profile_features = _profile_features(frames, profile)
    if not profile_features["available"]:
        issues.append("profile_steps_unavailable")
    else:
        legality = profile_features["frame_legality"]
        if legality["jump_count"]:
            issues.append("profile_frame_jump")
        if legality["missing_count"]:
            issues.append("profile_frame_missing")
        if legality["invalid_type_count"]:
            issues.append("profile_frame_invalid_type")
        if legality["out_of_range_count"]:
            issues.append("profile_frame_out_of_range")
        if not legality["complete"]:
            issues.append("profile_frame_incomplete")
        if not profile_features["adherence"]["available"]:
            issues.append("profile_adherence_unavailable")

    context = workflow.get("context") if isinstance(workflow, dict) else None
    targets = {
        "target_dose_weight": _target_entry(context, "targetDoseWeight", "g"),
        "target_yield": _target_entry(context, "targetYield", "g"),
        "target_water_volume": _target_entry(context, "targetWaterVolume", "mL"),
    }

    stop_reason_raw = shot.get("stopReason") if isinstance(shot, dict) else None
    stop_reason_present = isinstance(shot, dict) and "stopReason" in shot and stop_reason_raw is not None
    stop_reason_valid = isinstance(stop_reason_raw, str) and bool(stop_reason_raw.strip())
    stop_reason = {
        "value": stop_reason_raw if isinstance(stop_reason_raw, str) else None,
        "present": stop_reason_present,
        "valid": stop_reason_valid,
        "invalid": stop_reason_present and not stop_reason_valid,
        "source": "shot.stopReason",
    }

    data_integrity = {
        "measurements_is_list": measurements_is_list,
        "measurements_missing": not isinstance(shot, dict) or "measurements" not in shot or shot.get("measurements") is None,
        "empty_measurements": measurements_is_list and frame_count == 0,
        "frame_count": frame_count,
        "valid_frame_count": valid_frame_count,
        "invalid_frame_count": invalid_frame_count,
        "machine_missing_frames": sum(
            1
            for frame in frames
            if isinstance(frame, dict) and not isinstance(frame.get("machine"), dict)
        ),
    }

    return {
        "schema_version": FEATURE_SCHEMA_VERSION,
        "extractor_version": EXTRACTOR_VERSION,
        "units": dict(_UNITS),
        "frame_count": frame_count,
        "valid_frame_count": valid_frame_count,
        "duration_seconds": duration_seconds,
        "sample_interval_stats": interval_summary,
        "phases": phases,
        "timestamp_integrity": timestamp_integrity,
        "series": series,
        "scale": scale_summary,
        "estimated_volume": estimated_volume,
        "profile": profile_features,
        "targets": targets,
        "stop_reason": stop_reason,
        "data_integrity": data_integrity,
        "issues": list(dict.fromkeys(issues)),
    }


def _annotation_number(
    annotations: Any, key: str
) -> tuple[float | None, str, str | None]:
    if not isinstance(annotations, dict):
        if annotations is None:
            return None, "missing", None
        return None, "invalid", "annotations_not_an_object"
    if key not in annotations or annotations[key] is None:
        return None, "missing", None
    number = _finite_number(annotations[key])
    if number is None:
        return None, "invalid", "not_a_finite_number"
    if number < 0:
        return None, "invalid", "negative"
    return number, "valid", None


def extract_outcome_labels(shot: dict[str, Any]) -> dict[str, Any]:
    annotations = shot.get("annotations") if isinstance(shot, dict) else None
    actual_yield, yield_status, yield_reason = _annotation_number(annotations, "actualYield")
    actual_dose, dose_status, dose_reason = _annotation_number(annotations, "actualDoseWeight")
    raw_labels: dict[str, Any] = {}
    for key in ("drinkTds", "drinkEy", "enjoyment"):
        number = _finite_number(annotations.get(key)) if isinstance(annotations, dict) else None
        raw_labels[key] = number
    return {
        "actual_yield": actual_yield,
        "yield_source": "annotations.actualYield" if yield_status == "valid" else "unavailable",
        "yield_status": yield_status,
        "yield_invalid_reason": yield_reason,
        "actual_dose_weight": actual_dose,
        "dose_source": "annotations.actualDoseWeight" if dose_status == "valid" else "unavailable",
        "dose_status": dose_status,
        "dose_invalid_reason": dose_reason,
        "drink_tds": raw_labels["drinkTds"],
        "drink_ey": raw_labels["drinkEy"],
        "enjoyment": raw_labels["enjoyment"],
    }


def _tracking_pair(
    target: dict[str, Any],
    actual: float | None,
    actual_status: str,
    actual_label: str,
    target_label: str,
) -> dict[str, Any]:
    missing_reasons: list[str] = []
    if not target.get("valid"):
        reason = target.get("reason")
        missing_reasons.append(f"{target_label}_{reason or 'unavailable'}")
    if actual_status != "valid" or actual is None:
        missing_reasons.append(f"{actual_label}_{actual_status}")
    target_value = target.get("value") if target.get("valid") else None
    entry: dict[str, Any] = {
        "available": False,
        "target_value": target_value,
        "target_unit": target.get("unit"),
        "actual_value": actual if actual_status == "valid" else None,
        "actual_unit": "g",
        "error": None,
        "absolute_error": None,
        "missing_reasons": missing_reasons,
    }
    if target_value is not None and actual is not None and actual_status == "valid":
        error = _safe_difference(actual, target_value)
        if error is not None:
            entry.update(
                {
                    "available": True,
                    "error": error,
                    "absolute_error": abs(error),
                    "missing_reasons": [],
                }
            )
        else:
            entry["missing_reasons"] = ["error_out_of_range"]
    return entry


def apply_outcome(telemetry: dict[str, Any], labels: dict[str, Any]) -> dict[str, Any]:
    features = copy.deepcopy(telemetry)
    actual_yield = labels.get("actual_yield")
    yield_status = labels.get("yield_status", "valid" if actual_yield is not None else "missing")
    actual_dose = labels.get("actual_dose_weight")
    dose_status = labels.get("dose_status", "valid" if actual_dose is not None else "missing")
    targets = features.get("targets", {})
    yield_tracking = _tracking_pair(
        targets.get("target_yield", {}),
        actual_yield,
        yield_status,
        "actual_yield",
        "target_yield",
    )
    dose_tracking = _tracking_pair(
        targets.get("target_dose_weight", {}),
        actual_dose,
        dose_status,
        "actual_dose",
        "target_dose",
    )
    dose_tracking["actual_source"] = labels.get("dose_source", "unavailable")
    dose_tracking["caveat"] = ACTUAL_DOSE_CAVEAT

    features["outcome"] = {
        "source": "Decaid shot annotations",
        "actual_yield": {
            "value": actual_yield,
            "unit": "g",
            "status": yield_status,
            "source": labels.get("yield_source", "unavailable"),
            "invalid_reason": labels.get("yield_invalid_reason"),
        },
        "actual_dose_weight": {
            "value": actual_dose,
            "unit": "g",
            "status": dose_status,
            "source": labels.get("dose_source", "unavailable"),
            "invalid_reason": labels.get("dose_invalid_reason"),
            "caveat": ACTUAL_DOSE_CAVEAT,
        },
        "drink_tds": labels.get("drink_tds"),
        "drink_ey": labels.get("drink_ey"),
        "enjoyment": labels.get("enjoyment"),
    }
    features["actual_yield"] = actual_yield
    features["yield_source"] = labels.get("yield_source", "unavailable")
    features["actual_dose_weight"] = actual_dose
    features["dose_source"] = labels.get("dose_source", "unavailable")
    features["target_tracking"] = {
        "available": yield_tracking["available"] or dose_tracking["available"],
        "yield": yield_tracking,
        "dose": dose_tracking,
    }
    features["estimated_volume_disclaimer"] = ESTIMATED_VOLUME_DISCLAIMER
    return features


def extract_features(shot: dict[str, Any]) -> dict[str, Any]:
    return apply_outcome(extract_telemetry(shot), extract_outcome_labels(shot))
