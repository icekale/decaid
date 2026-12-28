from __future__ import annotations

import csv
import io
import json
import sqlite3
from typing import Any, Callable

from .features import (
    ESTIMATED_VOLUME_DISCLAIMER,
    EXTRACTOR_VERSION,
    FEATURE_SCHEMA_VERSION,
)
from .reviews import LABEL_FIELDS
from .rules import (
    PROCESS_CONSISTENCY_DISCLAIMER,
    RULE_SCHEMA_VERSION,
    RULE_VERSION,
)
from .store import iter_analysis_rows
from .time_utils import utc_now_iso

EXPORT_SCHEMA_VERSION = 2
_SPREADSHEET_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

CSV_COLUMNS = [
    "source_instance",
    "source_shot_id",
    "current_revision_id",
    "canonical_hash",
    "feature_input_hash",
    "extractor_version",
    "rule_version",
    "fetched_at",
    "shot_timestamp",
    "shot_timestamp_utc",
    "profile_title",
    "first_seen_at",
    "last_seen_at",
    "soft_deleted_at",
    "deleted",
    "frame_count",
    "valid_frame_count",
    "duration_seconds",
    "preinfusion_seconds",
    "pouring_seconds",
    "phase_coverage_ratio",
    "flow_mean",
    "flow_max",
    "flow_min",
    "flow_stddev",
    "flow_coverage_ratio",
    "pressure_mean",
    "pressure_max",
    "pressure_min",
    "pressure_stddev",
    "pressure_coverage_ratio",
    "group_temperature_mean",
    "group_temperature_max",
    "group_temperature_stddev",
    "group_temperature_coverage_ratio",
    "mix_temperature_mean",
    "mix_temperature_max",
    "mix_temperature_stddev",
    "mix_temperature_coverage_ratio",
    "scale_available",
    "scale_coverage_ratio",
    "scale_unique_samples",
    "scale_stale_frames",
    "weight_mean",
    "weight_max",
    "weight_stddev",
    "weight_flow_mean",
    "weight_flow_max",
    "weight_flow_stddev",
    "estimated_volume_value",
    "estimated_volume_unit",
    "estimated_volume_source",
    "estimated_volume_estimated",
    "estimated_volume_is_yield",
    "estimated_volume_disclaimer",
    "actual_yield",
    "yield_source",
    "actual_dose_weight",
    "dose_source",
    "dose_caveat",
    "outcome_source",
    "drink_tds",
    "drink_ey",
    "enjoyment",
    "target_dose_weight",
    "target_yield",
    "target_water_volume",
    "stop_reason",
    "data_completeness_available",
    "data_completeness_score",
    "data_completeness_complete",
    "profile_adherence_available",
    "profile_adherence_fit_score",
    "profile_adherence_coverage_ratio",
    "pressure_mae_bar",
    "flow_mae_ml_s",
    "process_consistency_available",
    "process_consistency_subscore",
    "process_consistency_coverage_ratio",
    "process_consistency_disclaimer",
    "target_tracking_available",
    "target_yield_error",
    "target_yield_absolute_error",
    "target_dose_error",
    "target_dose_absolute_error",
    "flag_data_completeness",
    "flag_profile_adherence_available",
    "flag_process_consistency_available",
    "flag_target_tracking_available",
    "flag_scale_data_available",
    "flag_estimated_volume_available",
    "flag_actual_yield_available",
    "issues",
    "missing_data_reasons",
    "local_version", "local_base_revision_id", "local_created_at", "local_state", "local_review_state",
    *("local_" + field for field in LABEL_FIELDS),
]


def _value(data: Any, *keys: str) -> Any:
    current = data
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _csv_row(record: dict[str, Any]) -> list[Any]:
    local = record["local_review"]
    review = local["review"] or {}
    features = record.get("features", {})
    assessment = record.get("assessment", {})
    flags = assessment.get("flags", {})
    series = features.get("series", {})
    scale = features.get("scale", {})
    volume = features.get("estimated_volume", {})
    outcome = features.get("outcome", {})
    targets = features.get("targets", {})
    target_tracking = features.get("target_tracking", {})
    tracking_yield = target_tracking.get("yield", {})
    tracking_dose = target_tracking.get("dose", {})
    adherence = assessment.get("profile_adherence", {})
    consistency = assessment.get("process_consistency", {})
    completeness = assessment.get("data_completeness", {})
    return [
        record.get("source_instance"),
        record.get("source_shot_id"),
        record.get("current_revision_id"),
        record.get("canonical_hash"),
        record.get("feature_input_hash"),
        features.get("extractor_version"),
        assessment.get("rule_version"),
        record.get("fetched_at"),
        record.get("shot_timestamp"),
        record.get("shot_timestamp_utc"),
        record.get("profile_title"),
        record.get("first_seen_at"),
        record.get("last_seen_at"),
        record.get("soft_deleted_at"),
        record.get("deleted"),
        features.get("frame_count"),
        features.get("valid_frame_count"),
        features.get("duration_seconds"),
        _value(features, "phases", "preinfusion_seconds"),
        _value(features, "phases", "pouring_seconds"),
        _value(features, "phases", "coverage_ratio"),
        _value(series, "flow", "mean"),
        _value(series, "flow", "max"),
        _value(series, "flow", "min"),
        _value(series, "flow", "stddev"),
        _value(series, "flow", "coverage_ratio"),
        _value(series, "pressure", "mean"),
        _value(series, "pressure", "max"),
        _value(series, "pressure", "min"),
        _value(series, "pressure", "stddev"),
        _value(series, "pressure", "coverage_ratio"),
        _value(series, "group_temperature", "mean"),
        _value(series, "group_temperature", "max"),
        _value(series, "group_temperature", "stddev"),
        _value(series, "group_temperature", "coverage_ratio"),
        _value(series, "mix_temperature", "mean"),
        _value(series, "mix_temperature", "max"),
        _value(series, "mix_temperature", "stddev"),
        _value(series, "mix_temperature", "coverage_ratio"),
        scale.get("available"),
        scale.get("coverage_ratio"),
        scale.get("unique_samples"),
        scale.get("stale_frames"),
        _value(scale, "weight", "mean"),
        _value(scale, "weight", "max"),
        _value(scale, "weight", "stddev"),
        _value(scale, "weight_flow", "mean"),
        _value(scale, "weight_flow", "max"),
        _value(scale, "weight_flow", "stddev"),
        volume.get("value"),
        volume.get("unit"),
        volume.get("source"),
        volume.get("estimated"),
        volume.get("is_yield"),
        volume.get("disclaimer") or ESTIMATED_VOLUME_DISCLAIMER,
        features.get("actual_yield"),
        features.get("yield_source"),
        features.get("actual_dose_weight"),
        features.get("dose_source"),
        _value(outcome, "actual_dose_weight", "caveat"),
        outcome.get("source"),
        outcome.get("drink_tds"),
        outcome.get("drink_ey"),
        outcome.get("enjoyment"),
        _value(targets, "target_dose_weight", "value"),
        _value(targets, "target_yield", "value"),
        _value(targets, "target_water_volume", "value"),
        _value(features, "stop_reason", "value"),
        completeness.get("available"),
        completeness.get("score"),
        completeness.get("complete"),
        adherence.get("available"),
        adherence.get("fit_score"),
        adherence.get("coverage_ratio"),
        _value(adherence, "pressure", "mae"),
        _value(adherence, "flow", "mae"),
        consistency.get("available"),
        consistency.get("subscore"),
        consistency.get("coverage_ratio"),
        consistency.get("disclaimer") or PROCESS_CONSISTENCY_DISCLAIMER,
        assessment.get("flags", {}).get("target_tracking_available"),
        tracking_yield.get("error"),
        tracking_yield.get("absolute_error"),
        tracking_dose.get("error"),
        tracking_dose.get("absolute_error"),
        flags.get("data_completeness"),
        flags.get("profile_adherence_available"),
        flags.get("process_consistency_available"),
        flags.get("target_tracking_available"),
        flags.get("scale_data_available"),
        flags.get("estimated_volume_available"),
        flags.get("actual_yield_available"),
        ";".join(features.get("issues", [])),
        ";".join(assessment.get("missing_data_reasons", [])),
        local["version"], local["base_revision_id"], local["created_at"], local["state"], review.get("state"),
        *(review.get(field) for field in LABEL_FIELDS),
    ]


def _format_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return ";".join(str(item) for item in value)
    if isinstance(value, float) and value != value:
        return ""
    if isinstance(value, str) and (value.startswith(_SPREADSHEET_FORMULA_PREFIXES)
                                  or value.lstrip().startswith(_SPREADSHEET_FORMULA_PREFIXES)):
        return "'" + value
    return str(value)


def render_csv(
    connection: sqlite3.Connection,
    source_instance: str,
    *,
    include_deleted: bool = False,
    now_factory: Callable[[], str] = utc_now_iso,
) -> str:
    records = iter_analysis_rows(
        connection,
        source_instance,
        include_deleted=include_deleted,
        now=now_factory(),
    )
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    for record in records:
        writer.writerow([_format_cell(value) for value in _csv_row(record)])
    return buffer.getvalue()


def render_json(
    connection: sqlite3.Connection,
    source_instance: str,
    *,
    include_deleted: bool = False,
    now_factory: Callable[[], str] = utc_now_iso,
) -> str:
    exported_at = now_factory()
    records = iter_analysis_rows(
        connection,
        source_instance,
        include_deleted=include_deleted,
        now=exported_at,
    )
    payload = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "exported_at": exported_at,
        "source_instance": source_instance,
        "record_count": len(records),
        "generator": {
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "extractor_version": EXTRACTOR_VERSION,
            "rule_schema_version": RULE_SCHEMA_VERSION,
            "rule_version": RULE_VERSION,
        },
        "records": records,
    }
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n"


def render_export(
    connection: sqlite3.Connection,
    source_instance: str,
    export_format: str,
    *,
    include_deleted: bool = False,
    now_factory: Callable[[], str] = utc_now_iso,
) -> tuple[str, str]:
    if export_format == "json":
        content = render_json(
            connection,
            source_instance,
            include_deleted=include_deleted,
            now_factory=now_factory,
        )
        return content, "application/json; charset=utf-8"
    if export_format == "csv":
        content = render_csv(
            connection,
            source_instance,
            include_deleted=include_deleted,
            now_factory=now_factory,
        )
        return content, "text/csv; charset=utf-8"
    raise ValueError("format must be json or csv")
