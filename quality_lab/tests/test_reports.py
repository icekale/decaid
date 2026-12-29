from datetime import datetime, timezone

from quality_lab import golden, store
from quality_lab.client import DecaidClient
from quality_lab.sync import perform_sync
from test_api_cli import SOURCE, _json, api
from test_insights import review_url
from test_lab import espresso
from test_prediction import label
from test_reviews import _post


def configured(i, seconds=20, **kwargs):
    shot = espresso(i, seconds=seconds, **kwargs)
    shot["workflow"]["context"].update(grinderModel="K6", grinderSetting="3,50" if i % 2 else "3.5")
    shot["annotations"]["actualDoseWeight"] = 17.5
    return shot


def report(base, key):
    return _json(review_url(base, str(key)))[2]["report"]


def test_existing_history_gains_time_index_on_startup(api, db, fake_decaid):
    base, _ = api
    fake_decaid.shots = {str(i): configured(i) for i in range(3)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    label(db, 2, 8)
    db.execute("DROP INDEX IF EXISTS idx_active_shots_utc")
    before = _json(review_url(base, "2"))[2]
    store.init_db(db)
    store.init_db(db)
    indexes = {row["name"] for row in db.execute("PRAGMA index_list(source_shots)")}
    assert "idx_active_shots_utc" in indexes
    assert _json(review_url(base, "2"))[2] == before


def test_report_is_deterministic_strictly_prior_and_review_aware(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): configured(i) for i in range(16)}
    shots["12"]["workflow"]["context"]["targetYield"] = 40
    shots["13"]["timestamp"] = "2026-01-25T08:00:00+08:00"
    shots["14"]["timestamp"] = "2026-01-24T09:00:00"
    shots["15"] = configured(15, 26)
    client = DecaidClient(fake_decaid.url)
    perform_sync(db, client, "other")
    perform_sync(db, client, SOURCE)
    initial = report(base, 15)
    assert initial["samples"] == 12 and initial["rating"] is None
    assert initial["metrics"]["duration"] == {"value": 26, "median": 20, "delta": 6, "samples": 12}
    assert initial["metrics"]["pressure"]["value"] == 9
    assert initial["metrics"]["yield_delta"]["value"] == 0.2
    assert initial["trend"]["points"][-1]["source_shot_id"] == "15"
    assert report(base, 14)["status"] == "unknown_time"
    shots["16"] = configured(16, 35)
    perform_sync(db, client, SOURCE)
    assert report(base, 15) == initial
    label(db, 1, None, state="excluded")
    label(db, 2, None, issues=["sensor"])
    label(db, 15, 0)
    assert report(base, 15)["samples"] == 10
    assert report(base, 15)["rating"] == 0
    assert report(base, 1)["status"] == "ineligible"


def test_drift_requires_persistence_and_recorded_settings(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): configured(i, 32 - i) for i in range(14)}
    shots["12"]["workflow"]["context"]["grinderSetting"] = "4"
    shots["13"]["annotations"]["actualDoseWeight"] = 18
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert report(base, 6)["trend"]["metrics"]["duration"]["status"] == "collecting"
    for i in (7, 10):
        assert report(base, i)["trend"]["metrics"]["duration"]["status"] == "observation"
    trend = report(base, 11)["trend"]
    assert trend["scope"] == "setup" and len(trend["points"]) == 12
    duration = trend["metrics"]["duration"]
    assert duration["status"] == "falling" and duration["slope"] == -1
    assert duration["start"] == 30 and duration["end"] == 23 and duration["mad"] == 1
    assert trend["metrics"]["flow"]["status"] == "steady"
    assert not trend["mixed"]
    changed = report(base, 12)["trend"]
    assert changed["scope"] == "setup" and changed["mixed"] and len(changed["points"]) == 1
    mixed = report(base, 13)["trend"]
    assert mixed["scope"] == "recipe" and mixed["mixed"]
    assert mixed["metrics"]["duration"]["status"] == "observation"
    label(db, 9, 7, dose_g=17)
    assert len(report(base, 11)["trend"]["points"]) == 2


def test_trend_stops_before_ambiguous_earlier_order(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): configured(i, 32 - i) for i in range(14)}
    shots["10"]["timestamp"] = "2026-01-19T08:00:00+08:00"
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    current = report(base, 13)
    assert current["samples"] == 13
    trend = current["trend"]
    assert [p["source_shot_id"] for p in trend["points"]] == ["11", "12", "13"]
    assert trend["metrics"]["duration"]["status"] == "collecting"
    assert trend["ambiguous_time"]


def test_trend_checks_for_ties_at_the_window_boundary(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): configured(i) for i in range(31)}
    shots["1"]["timestamp"] = shots["0"]["timestamp"]
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    trend = report(base, 30)["trend"]
    assert trend["ambiguous_time"] and len(trend["points"]) == 29
    assert trend["points"][0]["source_shot_id"] == "2"


def test_missing_cached_targets_cannot_turn_target_doses_into_drift(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): configured(i, 32 - i) for i in range(12)}
    for shot in shots.values():
        shot["annotations"]["actualDoseWeight"] = 18
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    db.execute("DELETE FROM shot_features")
    current = report(base, 11)
    assert current["dose_source"] == "target"
    assert current["trend"]["scope"] == "recipe"
    assert current["trend"]["metrics"]["duration"]["status"] == "observation"
    assert not current["trend"]["mixed"]


def test_missing_or_malformed_historical_flow_is_skipped_per_metric(api, db, fake_decaid):
    base, _ = api
    fake_decaid.shots = {str(i): configured(i) for i in range(12)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    db.execute("""UPDATE shot_features SET features_json=json_set(features_json, '$.series.flow.mean','n/a')
                  WHERE source_shot_id='4'""")
    current = report(base, 11)
    assert current["metrics"]["flow"]["samples"] == 10
    assert current["metrics"]["pressure"]["samples"] == 11
    assert current["trend"]["metrics"]["flow"]["samples"] == 11
    assert current["trend"]["metrics"]["flow"]["threshold"] == 0.6


def test_trend_caps_history_and_handles_noise_missing_values_and_spikes(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): configured(i, 20 + i % 2) for i in range(35)}
    shots["34"] = configured(34, 40)
    for i in range(10, 34):
        shots[str(i)]["annotations"].pop("actualYield")
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    trend = report(base, 34)["trend"]
    assert len(trend["points"]) == 30 and trend["points"][0]["source_shot_id"] == "5"
    assert trend["metrics"]["duration"]["status"] == "steady"
    assert trend["metrics"]["yield_delta"]["samples"] == 6
    assert trend["metrics"]["yield_delta"]["status"] == "collecting"


def test_drift_stops_at_batch_and_grinder_changes_and_missing_setup(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): configured(i, 20 + i) for i in range(18)}
    shots["12"]["workflow"]["context"]["beanBatchId"] = "other"
    shots["14"]["workflow"]["context"]["grinderModel"] = "another"
    shots["16"] = espresso(16, batch=None)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert report(base, 11)["trend"]["metrics"]["duration"]["status"] == "rising"
    for i in (13, 15, 17):
        assert len(report(base, i)["trend"]["points"]) == 1
    assert report(base, 16)["trend"]["metrics"]["duration"]["status"] == "observation"


def test_similar_shares_normalized_dial_and_provenance_with_trends(api, db, fake_decaid):
    base, _ = api
    batch = {"batch": "B", "name": "Bourbon", "grinder": "K6", "grind_setting": "3,50"}
    assert _post(base + "/api/v1/beans", {"source_instance": SOURCE, "expected_version": 0,
                                         "active": "B", "batch": batch})[0] == 200
    stamp = datetime.now(timezone.utc).isoformat()
    fake_decaid.shots = {"0": configured(0), "1": configured(1), "2": espresso(2, stamp=stamp, batch=None)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    url = review_url(base, "0").removesuffix("review") + "similar"

    def dials():
        items = _json(url)[2]["items"]
        for item in items:
            point = report(base, item["source_shot_id"])["trend"]["points"][-1]
            assert item["setting"] == point["setting"]
            assert item["inferred_grind"] == point["inferred_grind"]
        return {r["source_shot_id"]: (r["setting"], r["inferred_grind"]) for r in items}

    assert dials() == {"1": ("3.5", False), "2": ("3.5", True)}
    label(db, 2, None, grind_setting="0")
    assert dials()["2"] == ("0", False)


def test_similar_shortlist_is_bounded_and_ignores_missing_telemetry(api, db, fake_decaid):
    base, _ = api
    fake_decaid.shots = {str(i): configured(i) for i in range(30)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    db.execute("UPDATE shot_features SET features_json='[]' WHERE source_shot_id='29'")
    db.execute("""UPDATE shot_features SET features_json=json_remove(features_json, '$.series.flow.stddev')
                  WHERE source_shot_id='28'""")
    db.execute("""UPDATE shot_features SET features_json=json_set(features_json, '$.series.pressure.coverage_ratio',0.7)
                  WHERE source_shot_id='27'""")
    url = review_url(base, "0").removesuffix("review") + "similar"
    result = _json(url)[2]
    assert result["screened"] == 24
    assert [row["source_shot_id"] for row in result["items"]] == ["26", "25", "24", "23", "22"]
    assert _json(url)[2] == result


def test_similar_distinguishes_phase_boundaries_on_identical_signals(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): configured(i) for i in range(3)}
    for frame in shots["2"]["measurements"][15:40]:
        frame["machine"]["state"]["substate"] = "preinfusion"
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    url = review_url(base, "0").removesuffix("review") + "similar"
    exact, shifted = _json(url)[2]["items"]
    assert exact["similarity"] == 100 and shifted["similarity"] < 100
    assert exact["phase_agreement"] == 1 and shifted["phase_agreement"] < 0.8


def test_similar_scopes_cache_and_live_eligibility(api, db, fake_decaid, monkeypatch):
    base, _ = api
    shots = fake_decaid.shots = {str(i): configured(i, pressure=9 - i / 10) for i in range(8)}
    shots["1"]["workflow"]["context"]["targetYield"] = 48
    shots["2"] = configured(2)
    shots["3"] = espresso(3, pressure=8.7, batch=None)
    shots["4"] = configured(4, 40)
    shots["5"] = configured(5, pressure=8.5, batch="another")
    key = "a/b%2Fc"
    shots[key] = dict(shots.pop("0"), id=key)
    client = DecaidClient(fake_decaid.url)
    perform_sync(db, client, "other")
    perform_sync(db, client, SOURCE)
    url = review_url(base, key).removesuffix("review") + "similar"
    assert _json(url + "?scope=x")[0] == 400
    assert _json(url + "?scope=recipe&scope=all")[0] == 400
    assert _json(url, "POST")[0] == 405
    assert _json(url.replace("a%2Fb%252Fc", "unknown"))[0] == 404
    assert _json(url + "?scope=high")[2]["status"] == "empty"
    assert _json(url + "?scope=golden")[2]["items"] == []
    missing = review_url(base, "3").removesuffix("review") + "similar?scope="
    for scope in ("batch", "grinder"):
        assert _json(missing + scope)[2]["status"] == "missing_" + scope
    loads = []
    grid = golden._grid

    def tracked(shot):
        loads.append(shot["id"])
        return grid(shot)

    monkeypatch.setattr(golden, "_grid", tracked)
    result = _json(url)[2]
    assert result["status"] == "ready" and result["source_instance"] == SOURCE
    assert len(result["items"]) == 5 and len(loads) == 7
    assert _json(url)[2] == result and len(loads) == 7
    first = result["items"][0]
    assert first["source_shot_id"] == "2" and first["similarity"] == 100
    assert first["coverage"] >= 0.8 and first["overlap"] == 1
    assert {x["source_shot_id"] for x in result["items"]} == {"2", "3", "5", "6", "7"}

    def search(scope):
        return {x["source_shot_id"]: x for x in _json(url + "?scope=" + scope)[2]["items"]}

    assert not search("all")["1"]["same_recipe"]
    assert "3" not in search("grinder") and "5" not in search("batch")
    label(db, 2, 8, golden=True)
    assert set(search("high")) == set(search("golden")) == {"2"}
    label(db, 2, None, state="excluded")
    assert "2" not in search("all") and not search("golden")
    shots["3"] = espresso(3, seconds=42)
    del shots["6"]
    perform_sync(db, client, SOURCE)
    assert set(search("recipe")) == {"5", "7"}
    label(db, key, None, state="excluded")
    assert _json(url)[2]["status"] == "ineligible"
