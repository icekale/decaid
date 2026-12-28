from __future__ import annotations

import json

import pytest

from quality_lab.features import extract_features
from quality_lab.rules import evaluate

from conftest import make_shot


def _strip_scale(shot_measurements):
    for frame in shot_measurements:
        frame["scale"] = None
    return shot_measurements


def test_baseline_shot_features_have_units_and_coverage():
    features = extract_features(make_shot())
    assert features["frame_count"] == 3
    assert features["duration_seconds"] == 1.0
    assert features["units"]["duration_seconds"] == "s"
    assert features["sample_interval_stats"]["mean"] == 0.5
    flow = features["series"]["flow"]
    assert (flow["unit"], flow["mean"], flow["max"], flow["stddev"]) == ("mL/s", 2.0, 2.0, 0.0)
    assert features["series"]["pressure"]["coverage_ratio"] == 1.0
    assert features["series"]["group_temperature"]["unit"] == "degC"
    assert features["scale"]["coverage_ratio"] == 1.0
    assert features["scale"]["weight"]["max"] == 36.0
    assert features["scale"]["weight_flow"]["mean"] == 1.5
    assert features["stop_reason"]["value"] == "targetWeight"
    assert features["profile"]["frame_legality"]["complete"] is True
    assert features["issues"] == []


def test_estimated_volume_is_never_yield():
    features = extract_features(make_shot())
    volume = features["estimated_volume"]
    assert volume["estimated"] is True
    assert volume["is_yield"] is False
    assert volume["source"] == "measurements[].volume"
    assert volume["value"] == 40.0
    assert features["actual_yield"] == 36.2
    assert features["actual_yield"] != volume["value"]


def test_actual_yield_only_from_annotations():
    no_annotation = extract_features(make_shot(annotations=None))
    assert no_annotation["actual_yield"] is None
    assert no_annotation["yield_source"] == "unavailable"
    assert no_annotation["scale"]["weight"]["max"] == 36.0

    invalid = extract_features(make_shot(annotations={"actualYield": "36"}))
    assert invalid["actual_yield"] is None
    assert invalid["outcome"]["actual_yield"]["status"] == "invalid"

    annotated = extract_features(make_shot(annotations={"actualYield": 35.5}))
    assert annotated["actual_yield"] == 35.5
    assert annotated["yield_source"] == "annotations.actualYield"


def test_target_dose_is_never_actual_dose():
    features = extract_features(make_shot(annotations={"actualYield": 36.0}))
    assert features["targets"]["target_dose_weight"]["value"] == 18.0
    assert features["actual_dose_weight"] is None
    assert features["dose_source"] == "unavailable"
    assert features["target_tracking"]["dose"]["available"] is False

    annotated = extract_features(make_shot(annotations={"actualDoseWeight": 18.5}))
    assert annotated["actual_dose_weight"] == 18.5
    assert annotated["dose_source"] == "annotations.actualDoseWeight"
    assert "not a measured dose" in annotated["outcome"]["actual_dose_weight"]["caveat"]


def test_target_tracking_requires_valid_target_and_actual():
    features = extract_features(make_shot(context={"targetYield": -1}))
    tracking = features["target_tracking"]["yield"]
    assert tracking["available"] is False
    assert tracking["error"] is None
    assert "target_yield_non_positive" in tracking["missing_reasons"]

    good = extract_features(make_shot())["target_tracking"]["yield"]
    assert good["available"] is True
    assert round(good["absolute_error"], 6) == 0.2


def test_empty_measurements_do_not_zero_fill():
    features = extract_features(
        make_shot(measurements=[], profile={"title": "Empty", "steps": []}, context={})
    )
    assert features["frame_count"] == 0
    assert features["duration_seconds"] is None
    assert features["series"]["flow"]["mean"] is None
    assert features["series"]["flow"]["coverage_ratio"] is None
    assert features["estimated_volume"]["value"] is None
    assert features["estimated_volume"]["available"] is False
    assert "empty_measurements" in features["issues"]
    assert "profile_steps_unavailable" in features["issues"]

    assessment = evaluate(features)
    assert assessment["flags"]["data_completeness"] is False
    assert assessment["flags"]["profile_adherence_available"] is False
    assert assessment["flags"]["process_consistency_available"] is False
    assert assessment["process_consistency"]["subscore"] is None
    assert "empty_measurements" in assessment["missing_data_reasons"]


def test_missing_or_malformed_measurements_are_reported():
    assert "measurements_missing" in extract_features({"id": "x"})["issues"]
    bogus = extract_features({"id": "x", "measurements": "bogus", "workflow": None})
    assert "measurements_not_a_list" in bogus["issues"]
    assert bogus["frame_count"] == 0


def test_missing_scale_is_flagged_and_volume_falls_back_to_flow_integration():
    measurements = _strip_scale(make_shot()["measurements"])
    for frame in measurements:
        frame["volume"] = None
    features = extract_features(make_shot(measurements=measurements))
    assert features["scale"]["available"] is False
    assert features["scale"]["coverage_ratio"] == 0.0
    assert features["scale"]["weight"]["mean"] is None
    assert "scale_unavailable" in features["issues"]
    volume = features["estimated_volume"]
    assert volume["source"] == "flow_integration"
    assert volume["value"] == 2.0
    assert volume["is_yield"] is False

    assessment = evaluate(features)
    assert assessment["flags"]["scale_data_available"] is False
    assert "scale_unavailable" in assessment["missing_data_reasons"]


def test_duplicate_and_non_monotonic_timestamps():
    measurements = make_shot()["measurements"]
    measurements[1]["machine"]["timestamp"] = measurements[0]["machine"]["timestamp"]
    measurements[2]["machine"]["timestamp"] = "2026-01-15T08:59:59.000"
    features = extract_features(make_shot(measurements=measurements))
    integrity = features["timestamp_integrity"]
    assert integrity["duplicate_interval_count"] == 1
    assert integrity["non_monotonic_interval_count"] == 1
    assert integrity["monotonic"] is False
    assert features["duration_seconds"] is None
    assert "duplicate_timestamps" in features["issues"]
    assert "non_monotonic_timestamps" in features["issues"]


def test_invalid_timestamps_are_counted_not_guessed():
    measurements = make_shot()["measurements"]
    measurements[0]["machine"]["timestamp"] = "not-a-time"
    del measurements[1]["machine"]["timestamp"]
    features = extract_features(make_shot(measurements=measurements))
    integrity = features["timestamp_integrity"]
    assert integrity["invalid_count"] == 1
    assert integrity["missing_count"] == 1
    assert integrity["valid_count"] == 1
    assert features["duration_seconds"] is None


def test_abnormal_numbers_are_excluded_without_crash():
    measurements = make_shot()["measurements"]
    measurements[0]["machine"]["flow"] = "abc"
    measurements[1]["machine"]["flow"] = True
    measurements[2]["machine"]["pressure"] = 1e300
    measurements[1]["volume"] = 5.0
    features = extract_features(make_shot(measurements=measurements))
    assert features["series"]["flow"]["invalid_count"] == 2
    assert features["series"]["flow"]["valid_count"] == 1
    assert features["series"]["pressure"]["stddev"] is None
    assert "pressure_statistics_overflow" in features["issues"]
    assert "volume_counter_non_monotonic" in features["issues"]
    json.dumps(features, allow_nan=False)


def test_profile_frame_legality_and_no_profile_steps():
    measurements = make_shot()["measurements"]
    measurements[1]["machine"]["profileFrame"] = 7
    measurements[2]["machine"]["profileFrame"] = "0"
    features = extract_features(make_shot(measurements=measurements))
    legality = features["profile"]["frame_legality"]
    assert legality["legal_count"] == 1
    assert legality["out_of_range_count"] == 1
    assert legality["invalid_type_count"] == 1
    assert legality["complete"] is False

    no_steps = extract_features(make_shot(profile={"title": "No steps"}))
    assert no_steps["profile"]["available"] is False
    assert no_steps["profile"]["adherence"]["available"] is False
    assert "profile_steps_unavailable" in no_steps["issues"]


def test_profile_adherence_measures_setpoint_error():
    measurements = make_shot()["measurements"]
    for frame in measurements:
        frame["machine"]["pressure"] = 6.0
    adherence = extract_features(make_shot(measurements=measurements))["profile"]["adherence"]
    assert adherence["pressure"]["mae"] == 3.0
    assert round(adherence["fit_score"], 6) == round(1 - 3.0 / 9.0, 6)


def test_unknown_stop_reason_is_preserved():
    features = extract_features(make_shot(stop_reason="somethingNew"))
    assert features["stop_reason"]["value"] == "somethingNew"
    missing = extract_features(make_shot(stop_reason=None))
    assert missing["stop_reason"]["present"] is False


def test_assessment_has_disclaimers_and_flags():
    assessment = evaluate(extract_features(make_shot()))
    flags = assessment["flags"]
    assert flags["data_completeness"] is True
    assert flags["profile_adherence_available"] is True
    assert flags["process_consistency_available"] is True
    consistency = assessment["process_consistency"]
    assert consistency["is_extraction_quality"] is False
    assert consistency["coverage_ratio"] == 1.0
    assert "not TDS" in consistency["disclaimer"]
    assert assessment["estimated_volume"]["is_yield"] is False
    assert assessment["estimated_volume"]["disclaimer"]
    assert isinstance(assessment["missing_data_reasons"], list)


def test_extraction_is_deterministic():
    shot = make_shot()
    assert json.dumps(extract_features(shot), sort_keys=True) == json.dumps(
        extract_features(shot), sort_keys=True
    )


def test_machine_setpoints_follow_the_active_step_and_ramp():
    shot = make_shot()
    shot["workflow"]["profile"]["steps"].extend([
        {"pump": "pressure", "pressure": 6}, {"pump": "flow", "flow": 4}
    ])
    first, second, third = shot["measurements"]
    first["machine"].update(pressure=3, targetPressure=3, targetFlow=100)
    second["machine"].update(profileFrame=2, flow=1.5, targetFlow=1, targetPressure=100)
    third["machine"].update(profileFrame=2, flow=2, targetFlow=2)
    features = extract_features(shot)
    adherence = features["profile"]["adherence"]
    assert adherence["pressure"]["mae"] == 0
    assert adherence["flow"]["mae"] == 0.25
    assert "profile_frame_jump" in features["issues"]


def test_missing_recorded_targets_do_not_fall_back_to_step_or_produce_score():
    shot = make_shot()
    for frame in shot["measurements"][1:]:
        del frame["machine"]["targetPressure"]
    assessment = evaluate(extract_features(shot))
    assert assessment["profile_adherence"]["compared_count"] == 1
    result = assessment["process_consistency"]
    assert result["coverage_ratio"] == pytest.approx(1 / 3)
    assert result["subscore"] is None
    assert "insufficient_setpoint_coverage" in assessment["missing_data_reasons"]


@pytest.mark.parametrize("middle", [None, "2026-01-15T09:00:00", "2026-01-15T09:00:02",
                                     "2026-01-15T09:00:00.5Z"])
def test_bad_interior_time_disables_duration_flow_integral_and_score(middle):
    shot = make_shot()
    shot["measurements"][1]["machine"]["timestamp"] = middle
    for frame in shot["measurements"]:
        frame.pop("volume")
    features = extract_features(shot)
    assert features["duration_seconds"] is None
    assert features["estimated_volume"]["value"] is None
    assert evaluate(features)["process_consistency"]["subscore"] is None
    if middle is None:
        assert features["sample_interval_stats"]["positive_count"] == 0


def test_phases_are_observed_intervals_and_unknown_states_are_excluded():
    shot = make_shot()
    shot["measurements"][0]["machine"]["state"]["substate"] = "preinfusion"
    phases = extract_features(shot)["phases"]
    assert phases["preinfusion_seconds"] == phases["pouring_seconds"] == 0.5
    assert phases["coverage_ratio"] == 1
    del shot["measurements"][1]["machine"]["state"]
    phases = extract_features(shot)["phases"]
    assert phases["pouring_seconds"] is None
    assert phases["coverage_ratio"] == 0.5


def test_reused_scale_samples_and_mid_shot_loss():
    shot = make_shot()
    first, second, third = shot["measurements"]
    second["scale"] = first["scale"]
    third["scale"] = None
    features = extract_features(shot)
    scale = features["scale"]
    assert scale["weight"]["valid_count"] == scale["weight_flow"]["valid_count"] == 1
    assert scale["coverage_ratio"] == pytest.approx(2 / 3)
    assert scale["duplicate_frames"] == 1
    assert scale["max_age_seconds"] == 0.5
    assert "scale_interrupted" in features["issues"]


def test_stale_or_empty_scale_frames_do_not_count_towards_coverage():
    shot = make_shot()
    first, second, third = shot["measurements"]
    first["scale"]["timestamp"] = "2026-01-15T08:59:58"
    second["scale"] = {}
    third["scale"] = None
    scale = extract_features(shot)["scale"]
    assert scale["stale_frames"] == 1
    assert scale["coverage_ratio"] == 0
    assert scale["weight"]["mean"] is None
