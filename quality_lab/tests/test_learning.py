from __future__ import annotations

import pytest

from quality_lab import prediction
from quality_lab.client import DecaidClient
from quality_lab.sync import perform_sync
from test_api_cli import SOURCE, _json, api
from test_insights import review_url
from test_prediction import label, sample

TITLE = sample(0)["workflow"]["profile"]["title"]


def learning_url(base):
    return base + "/api/v1/learning"


def learning(base):
    status, _, body = _json(learning_url(base))
    assert status == 200
    return body


def profile(payload):
    return next(item for item in payload["profiles"] if item["profile"] == TITLE)


@pytest.fixture
def stocked(api, fake_decaid):
    base, _ = api
    fake_decaid.shots = {str(i): sample(i) for i in range(40)}
    assert _json(base + "/api/v1/sync", "POST")[2]["created"] == 40
    return base


def test_empty_source_reports_no_profiles_and_zero_gaps(api):
    base, _ = api
    payload = learning(base)
    assert payload["profiles"] == [] and payload["minimum"] == 35
    assert payload["gaps"]["eligible"] == 0 and payload["gaps"]["unrated_eligible"] == 0


def test_next_and_reference_bases_match_the_rating_estimator(stocked, db):
    for i in range(35):
        label(db, i, 0 if i % 2 == 0 else 10, dose_g=18, yield_g=36, tds=8, ey=20)
    item = profile(learning(stocked))
    assert item["next"]["samples"] == 35 and item["next"]["status"] == "ready"
    assert item["next"]["validation"]["count"] == 20
    reference = item["reference"]
    assert reference["source_shot_id"] == "39"
    estimator = _json(review_url(stocked, "39"))[2]["prediction"]
    assert reference["samples"] == estimator["samples"] == 35
    assert reference["status"] == estimator["status"] == "ready"


def test_collecting_then_uniform_at_the_thirty_fifth_rating(stocked, db):
    for i in range(34):
        label(db, i, 6)
    assert profile(learning(stocked))["next"]["status"] == "collecting"
    label(db, 34, 6)
    item = profile(learning(stocked))
    assert item["next"]["samples"] == 35 and item["next"]["status"] == "uniform"


def test_valid_zero_is_a_rating_and_counts_toward_the_gate(stocked, db):
    for i in range(35):
        label(db, i, 0)
    item = profile(learning(stocked))
    assert item["next"]["samples"] == 35 and item["next"]["status"] == "uniform"
    assert item["rated_shots"] == 35


def test_reverse_backfill_has_no_earlier_training_and_matches_the_estimator(stocked, db):
    for i in reversed(range(35)):
        label(db, i, 0 if i % 2 == 0 else 10)
    item = profile(learning(stocked))
    assert item["next"]["status"] == "validating"
    assert item["next"]["validation"]["count"] == 0
    estimator = _json(review_url(stocked, item["reference"]["source_shot_id"]))[2]["prediction"]
    assert item["reference"]["status"] == estimator["status"]


def test_local_time_rating_is_a_gap_not_a_sample(api, fake_decaid, db):
    base, _ = api
    shots = {str(i): sample(i) for i in range(3)}
    shots["naive"] = sample(50)
    shots["naive"]["id"] = "naive"
    shots["naive"]["timestamp"] = "2026-01-20T09:00:00"
    fake_decaid.shots = shots
    _json(base + "/api/v1/sync", "POST")
    label(db, 0, 8)
    label(db, "naive", 8)
    payload = learning(base)
    item = profile(payload)
    assert item["next"]["samples"] == 1
    assert item["offset_rated"] == 1 and item["local_rated"] == 1
    assert payload["gaps"]["no_offset_time"] == 1


def test_source_isolation_for_other_sources(stocked, db, fake_decaid):
    perform_sync(db, DecaidClient(fake_decaid.url), "other")
    label(db, 15, 9, source="other")
    for i in range(10):
        label(db, i, 5)
    payload = learning(stocked)
    assert payload["source_instance"] == SOURCE
    assert profile(payload)["offset_rated"] == 10


def test_gaps_tuning_groups_and_consistency_of_counts(stocked, db):
    for i in range(5):
        label(db, i, 7, coffee_batch="spring", grinder="K6", grind_setting="3.4")
    for i in range(5, 8):
        label(db, i, 6, coffee_batch="spring", grinder="K6", grind_setting="3.5")
    label(db, 8, None)
    payload = learning(stocked)
    assert payload["tuning"] == {"min_group": 5, "median_gain": 1, "alpha": 0.05,
                                 "groups": 2, "groups_with_minimum": 1}
    gaps = payload["gaps"]
    assert gaps["eligible"] == 40 and gaps["unrated_eligible"] == 32
    assert gaps["missing_batch"] == 32 and gaps["missing_grinder"] == 32 and gaps["missing_dial"] == 32
    assert gaps["missing_measured_dose"] == 40 and gaps["missing_measured_yield"] == 0
    assert gaps["source_enjoyment_unconfirmed"] == 32
    assert gaps["stale"] == 0


def test_source_scores_and_measured_weights_match_the_editor(api, fake_decaid, db):
    base, _ = api
    shots = {str(i): sample(i) for i in range(6)}
    shots["0"]["annotations"].update(actualDoseWeight=18.0, actualYield=36.0)
    shots["1"]["annotations"].update(actualDoseWeight=17.5, actualYield=36.0)
    shots["2"]["annotations"].update(actualDoseWeight=18.0, actualYield=36.2)
    shots["3"]["annotations"].update(enjoyment=0)
    shots["4"]["annotations"].update(enjoyment=83)
    shots["5"]["annotations"].update(enjoyment="8", actualDoseWeight=0)
    fake_decaid.shots = shots
    _json(base + "/api/v1/sync", "POST")
    label(db, 1, 6, dose_g=17.5)
    payload = learning(base)
    gaps = payload["gaps"]
    assert gaps["missing_measured_dose"] == 5
    assert gaps["missing_measured_yield"] == 0
    assert gaps["source_enjoyment_unconfirmed"] == 2
    assert sorted(payload["source_enjoyment_ids"]) == ["0", "2"]


def test_incomplete_reference_does_not_inherit_the_next_estimate(stocked, db, monkeypatch):
    label(db, 1, 7)
    vector = prediction._vector
    monkeypatch.setattr(prediction, "_vector", lambda features: None if features["series"]["pressure"]["mean"] == 6
                        else vector(features))
    label(db, 39, 7, issues=["scale"])
    item = profile(learning(stocked))
    estimate = _json(review_url(stocked, item["reference"]["source_shot_id"]))[2]["prediction"]
    assert item["next"]["samples"] == 1
    assert item["reference"]["status"] == estimate["status"] == "incomplete"
    assert item["reference"]["samples"] == estimate["samples"] == 0


def test_reference_agrees_with_estimator_when_distant(stocked, db, monkeypatch):
    for i in range(35):
        label(db, i, 0 if i % 2 == 0 else 10)
    original = prediction._nearest
    monkeypatch.setattr(prediction, "_nearest", lambda samples, target: [] if len(samples) == 35 else original(samples, target))
    item = profile(learning(stocked))
    estimator = _json(review_url(stocked, item["reference"]["source_shot_id"]))[2]["prediction"]
    assert estimator["status"] == "distant"
    assert item["reference"]["status"] == "distant"
    assert item["reference"]["validation"] == estimator["validation"] and estimator["validation"]["count"] == 20


def test_learning_endpoint_is_read_only(stocked, db):
    before = db.total_changes
    learning(stocked)
    assert db.total_changes == before
