import random
from datetime import datetime, timedelta, timezone

import pytest

from conftest import make_shot
from quality_lab import features, reviews, store
from quality_lab.client import DecaidClient
from quality_lab.sync import perform_sync
from test_api_cli import SOURCE, _json, api
from test_insights import review_url
from test_reviews import _edit, _post


def sample(i, pressure=None):
    time = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)
    shot = make_shot(str(i), timestamp=time.isoformat())
    for frame in shot["measurements"]:
        frame["machine"]["pressure"] = pressure if pressure is not None else 6 + 3 * (i % 2)
    shot["annotations"]["enjoyment"] = 10
    return shot


def label(db, i, rating, source=SOURCE, **fields):
    key = str(i)
    row = store.get_shot_row(db, source, key)
    version = reviews.current(db, source, key)["version"]
    review = {"state": "accepted", **fields}
    if rating is not None:
        review["rating"] = rating
    reviews.save(db, source, key, {"source_instance": source, "base_revision_id": row["current_revision_id"],
                                   "expected_version": version, "review": review})


@pytest.fixture
def history(api, fake_decaid):
    base, _ = api
    fake_decaid.shots = {str(i): sample(i) for i in range(40)}
    assert _json(base + "/api/v1/sync", "POST")[2]["created"] == 40
    return base


def prediction(base, i=38, suffix=""):
    status, _, data = _json(review_url(base, str(i)) + suffix)
    assert status == 200
    return data["prediction"]


def test_explicit_local_labels_only_and_held_out_current_shot(history, db, fake_decaid):
    result = prediction(history)
    assert result["status"] == "collecting" and result["score"] is None
    assert result["samples"] == 0 and result["minimum"] == 35
    for i in range(35):
        label(db, i, 0 if i % 2 == 0 else 10, dose_g=3, yield_g=1, tds=0, sweetness=1)
    ready = prediction(history)
    assert ready["status"] == "ready" and ready["score"] == 0
    assert ready["samples"] == 35
    assert ready["validation"]["count"] == 20
    assert ready["validation"]["mae"] == 0 < ready["validation"]["median_mae"]
    assert len(ready["neighbors"]) == 5
    assert prediction(history, 37)["score"] == 10
    assert prediction(history, 34)["status"] == "collecting"
    assert prediction(history, suffix="?window=10&accepted_only=true") == ready
    url = review_url(history, "38")
    assert _post(url, _edit(_json(url)[2], {"state": "accepted", "rating": 10}))[0] == 200
    assert prediction(history) == ready
    assert _json(url)[2]["review"]["rating"] == 10
    fake_decaid.shots["38"]["annotations"].update(enjoyment=0, actualDoseWeight=99, actualYield=123)
    _json(history + "/api/v1/sync", "POST")
    assert prediction(history) == ready
    assert _post(url, _edit(_json(url)[2], None))[0] == 200
    assert _json(url)[2]["review"] is None
    assert all(call["method"] == "GET" for call in fake_decaid.requests)


def test_revisions_scopes_missing_and_stale_labels(history, db, fake_decaid):
    shots = fake_decaid.shots
    perform_sync(db, DecaidClient(fake_decaid.url), "other")
    label(db, 15, 9, source="other")
    for i in range(12):
        label(db, i, 5)
    label(db, 0, 6)
    label(db, 1, 8, state="excluded")
    label(db, 2, 8, issues=["sensor"])
    label(db, 3, None)
    shots["4"]["measurements"][0]["machine"]["pressure"] = 2
    del shots["5"]
    shots["6"]["timestamp"] = "2026-01-03T05:00:00"
    shots["7"]["timestamp"] = shots["38"]["timestamp"]
    shots["8"]["timestamp"] = "2029-03-02T00:00:00Z"
    shots["9"]["workflow"]["profile"]["title"] = "Other"
    shots["10"]["measurements"] = []
    shots["11"]["annotations"]["actualYield"] = 0
    _json(history + "/api/v1/sync", "POST")
    label(db, 9, 8)
    label(db, 10, 8)
    result = prediction(history)
    assert result["samples"] == 1 and result["stale"] == 1
    assert prediction(history, 1)["status"] == "excluded"
    assert prediction(history, 2)["status"] == "issues"
    assert prediction(history, 4)["status"] == "stale"
    assert prediction(history, 10)["status"] == "incomplete"
    assert prediction(history, 11)["status"] == "incomplete"
    assert prediction(history, 5, "?include_deleted=true")["status"] == "deleted"
    url = review_url(history, "0")
    assert _post(url, _edit(_json(url)[2], None))[0] == 200
    assert prediction(history)["samples"] == 0


def test_validation_uses_strict_save_time_and_abstains_on_weak_signal(history, db, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(reviews, "utc_now_iso", lambda: "2026-05-01T00:00:00Z")
        for i in range(35):
            label(db, i, 6 if i % 2 else 8)
    result = prediction(history)
    assert result["status"] == "validating" and result["score"] is None
    assert result["validation"]["count"] == 0
    for i in reversed(range(35)):
        label(db, i, 7)
    result = prediction(history)
    assert result["status"] == "uniform" and result["score"] is None
    for i in range(35):
        label(db, i, 7 if i != 34 else 10)
    result = prediction(history)
    assert result["status"] == "weak" and result["score"] is None
    assert result["validation"]["mae"] >= result["validation"]["median_mae"]


def test_no_extrapolation_or_maintenance_prediction(history, db, fake_decaid):
    for i in range(35):
        label(db, i, 8 if i % 2 else 3)
    shots = fake_decaid.shots
    shots["38"] = sample(38, 25)
    shots["37"]["workflow"]["profile"]["title"] = "清洁/循环5次"
    shots["36"]["timestamp"] = "unknown"
    _json(history + "/api/v1/sync", "POST")
    assert prediction(history)["status"] == "distant"
    assert prediction(history)["score"] is None
    assert prediction(history, 37)["status"] == "maintenance"
    assert prediction(history, 36)["status"] == "unknown_time"


def test_backfilled_reviews_require_earlier_shots_and_earlier_labels(history, db):
    for i in reversed(range(35)):
        label(db, i, 10 if i % 2 else 0)
    result = prediction(history)
    assert result["status"] == "validating" and result["validation"]["count"] == 0
    for i in range(35):
        label(db, i, 10 if i % 2 else 0)
    result = prediction(history)
    assert result["status"] == "ready" and result["validation"]["mae"] == 0
    label(db, 19, 0)
    edited = prediction(history)
    assert edited["samples"] == 35
    assert edited["validation"]["mae"] == 0.5
    label(db, 19, 0, issues=["timing"])
    assert prediction(history)["samples"] == 34
    assert prediction(history)["score"] is None


def test_no_score_on_noise_or_a_tiny_advantage(history, db):
    rng = random.Random(7)
    for i in range(35):
        label(db, i, rng.randrange(11))
    result = prediction(history)
    assert result["status"] == "weak" and result["score"] is None
    for i in range(35):
        label(db, i, 6.1 if i % 2 else 6)
    result = prediction(history)
    assert result["validation"]["mae"] < result["validation"]["median_mae"]
    assert result["status"] == "weak" and result["score"] is None


def test_old_telemetry_skipped_on_read_and_repaired_with_index_at_startup(history, db):
    label(db, 0, 7)
    db.execute("""UPDATE shot_features SET features_json='{"schema_version":0}' WHERE source_shot_id='0'""")
    db.execute("UPDATE shot_index SET duration_seconds=-1 WHERE revision_id=?",
               (store.get_shot_row(db, SOURCE, "0")["current_revision_id"],))
    assert prediction(history)["samples"] == 0
    assert _json(review_url(history, "0"))[2]["features"]["schema_version"] == features.FEATURE_SCHEMA_VERSION
    assert db.execute("SELECT features_json FROM shot_features WHERE source_shot_id='0'").fetchone()[0] == '{"schema_version":0}'
    store.init_db(db)
    assert prediction(history)["samples"] == 1
    assert db.execute("SELECT duration_seconds FROM current_reviews WHERE source_shot_id='0'").fetchone()[0] == 1
    assert reviews.current(db, SOURCE, "0")["review"]["rating"] == 7


def test_measurement_coverage_and_invalid_vs_missing_yield(history, db, fake_decaid):
    shots = fake_decaid.shots
    del shots["0"]["measurements"][0]["machine"]["flow"]
    del shots["1"]["annotations"]["actualYield"]
    shots["2"]["annotations"]["actualYield"] = -1
    _json(history + "/api/v1/sync", "POST")
    for i in range(3):
        label(db, i, 6)
    assert prediction(history)["samples"] == 1
    assert prediction(history, 0)["status"] == "incomplete"
    assert prediction(history, 1)["status"] == "collecting"
    assert prediction(history, 2)["status"] == "incomplete"
