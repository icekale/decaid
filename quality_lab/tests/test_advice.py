import csv
import io
import random
from datetime import datetime, timedelta

import pytest

from quality_lab import advice as adjustments, reviews, store
from quality_lab.client import DecaidClient
from quality_lab.prediction import Sample
from quality_lab.sync import perform_sync
from test_api_cli import SOURCE, _json, _request, api
from test_insights import review_url
from test_prediction import label, sample
from test_reviews import _edit, _post


def brew(i, *, setting="B", dose=18, temp=92):
    record = sample(i)
    flow = record["workflow"]
    flow["context"].update(beanBatchId="batch-1", grinderId="mill", grinderSetting=setting, targetDoseWeight=dose)
    step = flow["profile"]["steps"][0]
    step["temperature"] = temp
    flow["profile"]["steps"].append({**step, "temperature": temp - 1})
    return record


def advice(base, i=10, suffix=""):
    status, _, result = _json(review_url(base, str(i)) + suffix)
    assert status == 200
    return result["advice"]


@pytest.mark.parametrize("change,axis,value", [
    ({"setting": "C"}, "grind", "C"), ({"setting": "2.50"}, "grind", "2.50"),
    ({"dose": 18.5}, "dose", 18.5), ({"temp": 91}, "temperature", 91),
])
def test_one_controlled_change_and_reference(api, fake_decaid, db, change, axis, value):
    base, _ = api
    fake_decaid.shots = {str(i): brew(i, **(change if i % 2 else {})) for i in range(11)}
    _json(base + "/api/v1/sync", "POST")
    for i in range(10):
        label(db, i, 9 if i % 2 else 6)
    result = advice(base)
    assert result["status"] == "trial" and result["parameter"] == axis
    assert result["suggested"] == value
    assert result["control"] == {"count": 5, "median": 6}
    assert result["alternative"] == {"count": 5, "median": 9}
    assert result["reference"]["source_shot_id"] == "9"
    assert advice(base, suffix="?window=10&accepted_only=true") == result
    label(db, 10, 10)
    assert advice(base)["control"]["count"] == 5
    label(db, 9, 5, issues=["sensor"])
    assert advice(base)["status"] == "collecting"
    assert all(item["method"] == "GET" for item in fake_decaid.requests)


def test_history_compares_annotated_doses_separately_from_targets(api, fake_decaid, db):
    base, _ = api
    shots = fake_decaid.shots = {str(i): brew(i) for i in range(11)}
    for i in range(1, 11):
        shots[str(i)]["annotations"]["actualDoseWeight"] = 17 if i % 2 else 17.5
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    for i in range(10):
        label(db, i, 9 if i % 2 else 6)
    result = advice(base)
    assert result["current"]["dose"] == 17.5
    assert result["control"]["count"] == 4
    assert result["status"] == "collecting"


def test_no_mixed_context_future_or_multi_change(api, fake_decaid, db):
    base, _ = api
    shots = fake_decaid.shots
    for i in range(23):
        shots[str(i)] = brew(i, setting="B" if i in (0, 1, 2, 21) else "C")
    for i, field in enumerate(("grinderId", "beanBatchId", "grinderBurrs", "grinderRpm", "targetYield", "targetDoseWeight"), 5):
        shots[str(i)]["workflow"]["context"][field] = 38
    shots["11"]["workflow"]["profile"]["steps"][0]["pressure"] = 8
    shots["12"]["workflow"]["profile"]["steps"][0]["temperature"] = 90
    shots["13"]["workflow"]["profile"]["title"] = "另一款配方"
    shots["14"]["annotations"]["actualYield"] = 18
    shots["15"]["timestamp"] = shots["21"]["timestamp"]
    shots["16"]["timestamp"] = "2025-03-01T13:30:00"
    shots["17"]["workflow"]["machine"] = {"serialNumber": "ABC"}
    _json(base + "/api/v1/sync", "POST")
    perform_sync(db, DecaidClient(fake_decaid.url), "other")
    label(db, 4, 8, source="other")
    for i in range(23):
        label(db, i, 5 if i < 3 else 9)
    label(db, 18, 9, state="excluded")
    del shots["19"]
    shots["20"]["measurements"][0]["machine"]["pressure"] = 7
    _json(base + "/api/v1/sync", "POST")
    assert advice(base, 21)["status"] == "collecting"
    assert advice(base, 21)["control"]["count"] == 3
    assert advice(base, 20)["status"] == "stale"
    assert advice(base, 19, "?include_deleted=true")["status"] == "deleted"
    assert advice(base, 18)["status"] == "excluded"


def test_sparse_guidance_uses_saved_observations_and_yield_first(api, fake_decaid, db):
    base, _ = api
    shots = fake_decaid.shots
    shots.update({str(i): sample(i) for i in range(6)})
    shots["1"]["annotations"]["actualYield"] = 25
    shots["2"]["workflow"]["profile"]["title"] = "清洁/循环5次"
    shots["3"]["workflow"]["profile"]["beverage_type"] = "pourover"
    shots["4"]["workflow"]["profile"]["steps"][0]["temperature"] = 91
    shots["5"]["stopReason"] = "disconnected"
    _json(base + "/api/v1/sync", "POST")
    assert advice(base, 0)["status"] == "missing"
    assert advice(base, 0)["current"]["temperature"] is None
    assert advice(base, 1)["status"] == "yield"
    assert advice(base, 1)["yield_tolerance"] == pytest.approx(1.8)
    assert advice(base, 2)["status"] == "maintenance"
    assert advice(base, 3)["status"] == "unsupported"
    assert advice(base, 4)["current"]["temperature"] == 91
    assert advice(base, 5)["status"] == "interrupted"
    for marks, expected in [(["fast"], "finer"), (["slow"], "coarser"), (["stalled"], "coarser"),
                            (["blonding"], "missing"), (["fast", "slow"], "conflict"),
                            (["fast", "channeling"], "preparation")]:
        label(db, 4, 7, observations=marks)
        assert advice(base, 4)["status"] == expected
    label(db, 4, 7, observations=["slow"], yield_g=20)
    assert advice(base, 4)["status"] == "yield"
    label(db, 4, 7, observations=["slow"], issues=["timing"])
    assert advice(base, 4)["status"] == "issues"


def test_local_setup_manual_weights_and_review_round_trip(api, fake_decaid, db):
    base, _ = api
    for i in range(11):
        shot = brew(i)
        shot["workflow"]["context"] = {"targetDoseWeight": 20, "targetYield": 36}
        fake_decaid.shots[str(i)] = shot
    _json(base + "/api/v1/sync", "POST")
    fields = {"coffee_batch": "埃塞 101", "grinder": "K6", "grind_setting": "2.1"}
    for i in range(10):
        label(db, i, 9 if i % 2 else 6, **fields, dose_g=17.5 if i % 2 else 18)
    url = review_url(base, "10")
    initial = _json(url)[2]
    for invalid in [1, [], " ", "a" * 121, "x\nZ"]:
        assert _post(url, _edit(initial, {"state": "accepted", "grinder": invalid}))[0] == 400
    assert _post(url, _edit(initial, {"state": "accepted", **fields}))[0] == 200
    assert advice(base)["status"] == "collecting"
    label(db, 10, 7, **fields, dose_g=18)
    result = advice(base)
    assert result["parameter"] == "dose" and result["suggested"] == 17.5
    assert result["current"]["dose_source"] == "manual"
    rows = list(csv.DictReader(io.StringIO(_request(base + "/api/v1/export?format=csv")[2].decode())))
    assert rows[0]["local_coffee_batch"] == fields["coffee_batch"]
    assert rows[0]["local_grind_setting"] == "2.1"
    assert _post(url, _edit(_json(url)[2], None))[0] == 200
    assert advice(base)["status"] == "missing"
    assert reviews.current(db, SOURCE, "10")["review"] is None
    assert store.get_source_shot_detail(db, SOURCE, "10")["shot"] == fake_decaid.shots["10"]


def test_keep_settings_when_difference_is_small_and_ignore_large_changes(api, fake_decaid, db):
    base, _ = api
    shots = fake_decaid.shots
    for i in range(21):
        shots[str(i)] = brew(i, setting="C" if i % 4 == 1 else "B", dose=19 if i % 4 == 2 else 18,
                             temp=94 if i % 4 == 3 else 92)
    _json(base + "/api/v1/sync", "POST")
    for i in range(20):
        label(db, i, [7, 7.5, 9, 9][i % 4])
    assert advice(base, 20)["status"] == "hold"
    assert advice(base, 20)["control"]["count"] == 5


def test_time_separation_decimal_dials_and_multiple_comparisons(api, fake_decaid, db):
    base, _ = api
    settings = ["2.5", "2,50", "2.50", "2，5", "2.5"]
    for i in range(26):
        dial = [settings[i // 4], "3", "4", "5"][i % 4] if i < 20 else "6"
        fake_decaid.shots[str(i)] = brew(i, setting="2.50" if i == 25 else dial)
    _json(base + "/api/v1/sync", "POST")
    for i in range(25):
        label(db, i, 10 if i >= 20 else 6)
    result = advice(base, 25)
    assert result["control"]["count"] == 5 and result["current"]["grind"] == "2.50"
    assert result["status"] == "hold" and result["candidates"] == 3
    for i in (1, 5, 9, 13):
        label(db, i, 9)
    assert advice(base, 25)["status"] == "hold"
    label(db, 2, 6, issues=["scale"])
    label(db, 3, 6, issues=["scale"])
    assert advice(base, 25)["suggested"] == "3"
    for i in range(20):
        label(db, i, 6, grind_setting="2.5")
    assert advice(base, 25)["status"] == "separated"


def test_random_ratings_rarely_trigger_a_trial(monkeypatch):
    rng = random.Random(20261229)
    groups = {}
    monkeypatch.setattr(adjustments, "_groups", lambda *args: groups.copy())
    shot = brew(50)
    for size, alternatives in [(5, 1), (5, 3), (10, 6)]:
        trials = 0
        for _ in range(400):
            for j in range(alternatives + 1):
                group = []
                groups[("grind", str(j)) if j else None] = group
                for i in range(size):
                    when = datetime(2026, 1, 1) + timedelta(days=i, minutes=j)
                    score = min(10, max(0, round(rng.gauss(7, 1.2))))
                    group.append(Sample(str(i), when.isoformat(), when, when, (), score, i))
            result = adjustments.suggest(None, shot, {}, 36, "collecting", [])
            trials += result["status"] == "trial"
        assert trials < 20
