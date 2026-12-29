from urllib.parse import quote

import pytest

from conftest import make_shot
from quality_lab.client import DecaidClient
from quality_lab.sync import perform_sync
from test_api_cli import _json, api
from test_reviews import _edit, _post

E61 = "E61 classic gently up to 10 bar"
CHINESE = "E61 经典 · 缓升至 10 巴"


def shot(key, day, title=E61, weight=36, dose=18):
    record = make_shot(key, timestamp=f"2026-01-{day:02d}T09:00:00+08:00",
                       annotations={"actualYield": weight, "actualDoseWeight": dose})
    record["workflow"]["profile"]["title"] = title
    return record


def review_url(base, key):
    return base + "/api/v1/source-shots/" + quote(key, safe="") + "/review"


def test_localized_profile_names_search_and_original_title(api, fake_decaid):
    base, _ = api
    fake_decaid.shots = {"a/b": shot("a/b", 1), "b": shot("b", 2, "自定义 E61"),
                         "c": shot("c", 3, "Adaptive v3"), "d": shot("d", 4, "温和香甜")}
    _json(base + "/api/v1/sync", "POST")
    for term in ("classic", "缓升", CHINESE):
        page = _json(base + "/api/v1/history?q=" + quote(term))[2]
        assert page["total"] == 1
        assert page["items"][0]["profile_display"] == CHINESE
        assert page["items"][0]["profile_title"] == E61
    assert _json(review_url(base, "a/b"))[2]["profile_display"] == CHINESE
    assert _json(review_url(base, "b"))[2]["profile_display"] == "自定义 E61"
    assert _json(review_url(base, "c"))[2]["profile_display"] == "自适应 v3"
    assert _json(review_url(base, "d"))[2]["profile_display"] == "温和香甜"
    assert _json(base + "/api/v1/source-shots/a%2Fb")[2]["shot"]["workflow"]["profile"]["title"] == E61


def test_baseline_uses_prior_comparable_shots_and_current_revision(api, fake_decaid, db):
    base, _ = api
    shots = fake_decaid.shots
    for day in range(1, 7):
        shots[str(day)] = shot(str(day), day, weight=day * 2 + 24)
    shots["now"] = shot("now", 10, weight=40)
    shots["same"] = shot("same", 10)
    shots["later"] = shot("later", 11)
    shots["other"] = shot("other", 8, CHINESE)
    shots["bad"] = shot("bad", 8, weight=0)
    shots["local"] = shot("local", 7)
    shots["local"]["timestamp"] = "2026-01-07T09:00:00"
    shots["broken"] = shot("broken", 7)
    shots["broken"]["measurements"] = []
    shots["removed"] = shot("removed", 7)
    shots["stale"] = shot("stale", 8)
    _json(base + "/api/v1/sync", "POST")
    perform_sync(db, DecaidClient(fake_decaid.url), "another")
    for key, state in (("1", "excluded"), ("2", "accepted"), ("stale", "accepted")):
        url = review_url(base, key)
        assert _post(url, _edit(_json(url)[2], {"state": state, "rating": 0, "yield_g": 12}))[0] == 200
    del shots["removed"]
    shots["stale"]["workflow"]["context"]["coffeeName"] = "changed"
    shots["6"]["annotations"]["actualYield"] = 46
    _json(base + "/api/v1/sync", "POST")
    url = review_url(base, "now")
    view = _json(url)[2]
    assert view["metrics"]["ratio"] == pytest.approx(40 / 18)
    baseline = view["baseline"]
    assert [row["source_shot_id"] for row in baseline["shots"]] == ["2", "3", "4", "5", "6"]
    assert baseline["metrics"]["actual_yield"] == {
        "count": 5, "mean": 34, "median": 32, "low": 30, "high": 34,
    }
    assert baseline["metrics"]["rating"] == {"count": 1, "mean": 0}
    assert baseline["metrics"]["manual_yield_g"] == {"count": 1, "mean": 12}
    assert baseline["metrics"]["flow_mae"] == {"count": 0, "mean": None}
    accepted = _json(url + "?accepted_only=true")[2]["baseline"]
    assert accepted["metrics"]["actual_yield"] == {"count": 1, "mean": 28}
    assert _json(review_url(base, "2"))[2]["baseline"]["shots"] == []


def test_utc_baseline_uses_fractional_seconds_offsets_and_id_at_window_boundary(api, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): shot(str(i), i) for i in range(1, 13)}
    shots["1"]["timestamp"] = "2026-01-02T00:00:00Z"
    shots["2"]["timestamp"] = "2026-01-02T08:00:00+08:00"
    shots["11"]["timestamp"] = "2026-01-11T09:00:00.000001+01:00"
    shots["12"]["timestamp"] = "2026-01-11T08:00:00.000002Z"
    shots["tie"] = shot("tie", 12)
    shots["tie"]["timestamp"] = "2026-01-11T16:00:00.000002+08:00"
    _json(base + "/api/v1/sync", "POST")
    rows = _json(review_url(base, "12") + "?window=10")[2]["baseline"]["shots"]
    assert [row["source_shot_id"] for row in rows] == [str(i) for i in range(2, 12)]


def test_manual_measurements_remain_independent_and_follow_review_state(api, fake_decaid):
    base, _ = api
    fake_decaid.shots = {"a": shot("a", 1), "b": shot("b", 2)}
    _json(base + "/api/v1/sync", "POST")
    first = review_url(base, "a")
    second = review_url(base, "b")
    data = {"state": "accepted", "dose_g": 17, "yield_g": 25.5, "tds": 9, "ey": 13.5}
    assert _post(first, _edit(_json(first)[2], data))[0] == 200
    stats = _json(second)[2]["baseline"]["metrics"]
    assert stats["ratio"]["mean"] == 2
    assert stats["manual_ratio"]["mean"] == 1.5
    assert stats["manual_tds"]["mean"] == 9
    assert stats["manual_ey"]["mean"] == 13.5
    assert _post(first, _edit(_json(first)[2], {**data, "state": "excluded"}))[0] == 200
    assert _json(first)[2]["metrics"]["manual_dose_g"] is None
    assert _json(second)[2]["baseline"]["metrics"]["manual_tds"]["count"] == 0


def test_baseline_skips_flagged_records_and_invalid_yield(api, fake_decaid):
    base, _ = api
    fake_decaid.shots = {"a": shot("a", 1), "b": shot("b", 2, weight="bad"), "c": shot("c", 3)}
    _json(base + "/api/v1/sync", "POST")
    first = review_url(base, "a")
    data = {"state": "accepted", "rating": 10, "issues": ["interrupted"]}
    assert _post(first, _edit(_json(first)[2], data))[0] == 200
    assert _json(review_url(base, "c"))[2]["baseline"]["shots"] == []


def test_matching_annotated_dose_is_flagged_in_comparison_and_baseline(api, fake_decaid):
    base, _ = api
    fake_decaid.shots = {"a": shot("a", 1), "b": shot("b", 2, dose=17), "c": shot("c", 3)}
    _json(base + "/api/v1/sync", "POST")
    view = _json(review_url(base, "c"))[2]
    assert view["dose_matches_target"] is True
    assert view["baseline"]["dose_matches_target_count"] == 1
    assert _json(review_url(base, "b"))[2]["dose_matches_target"] is False


def test_window_order_limits_and_missing_metrics(api, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots
    for day in range(1, 16):
        shots[str(day)] = shot(str(day), day, dose=0, weight=None if day == 14 else 35)
        shots[str(day)]["timestamp"] = f"2026-01-{day:02d}T08:00:00"
    for name in ("清洁/循环5次", "Cleaning/Forward Flush x5", "Test/Flow calibration", ""):
        for day in (1, 2):
            key = name + str(day)
            shots[key] = shot(key, day, title=name)
    _json(base + "/api/v1/sync", "POST")
    url = review_url(base, "15")
    view = _json(url + "?window=10")[2]
    assert view["metrics"]["ratio"] is None
    baseline = view["baseline"]
    assert [row["source_shot_id"] for row in baseline["shots"]] == [str(i) for i in range(5, 15)]
    assert baseline["metrics"]["actual_yield"]["count"] == 9
    assert baseline["metrics"]["actual_dose_weight"]["count"] == 0
    assert baseline["metrics"]["duration_seconds"]["count"] == 10
    for name in ("清洁/循环5次", "Cleaning/Forward Flush x5", "Test/Flow calibration", ""):
        assert _json(review_url(base, name + "2"))[2]["baseline"]["shots"] == []
    for query in ("window=11", "window=", "window=abc", "accepted_only=maybe"):
        assert _json(url + "?" + query)[0] == 400
