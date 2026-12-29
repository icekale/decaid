from contextlib import closing
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from conftest import make_shot
from quality_lab import diagnostics, golden, reviews, store
from quality_lab.client import DecaidClient
from quality_lab.sync import perform_sync
from test_api_cli import SOURCE, _json, api
from test_insights import review_url
from test_reviews import _edit, _post


def espresso(i, *, pressure=9, seconds=20, batch="lot", stamp=None):
    origin = datetime(2026, 1, 10, tzinfo=timezone.utc)
    shot = make_shot(str(i), timestamp=stamp or (origin + timedelta(days=i)).isoformat())
    if batch:
        shot["workflow"]["context"]["beanBatchId"] = batch
    sample = shot["measurements"][0]["machine"]
    frames = []
    for index in range(seconds * 5 + 1):
        timestamp = (origin + timedelta(seconds=index / 5)).isoformat()
        phase = "pouring" if index >= 15 else "preinfusion"
        machine = dict(sample, timestamp=timestamp, pressure=pressure, state={"state": "espresso", "substate": phase})
        frames.append({"machine": machine, "scale": {"timestamp": timestamp, "weight": index * 7 / 20}})
    shot["measurements"] = frames
    return shot


def test_rolling_diagnostics_intervals_exclusions_and_recipe_identity(api, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): espresso(i) for i in range(17)}
    shots["12"] = espresso(12, seconds=30)
    for frame in shots["12"]["measurements"][35:62]:
        frame["machine"].update(pressure=6, flow=4)
    shots["13"]["workflow"]["profile"]["steps"][0]["pressure"] = 8
    shots["14"]["workflow"]["profile"]["title"] = "Cleaning/Forward flush"
    shots["15"]["measurements"][8]["machine"]["timestamp"] = "invalid"
    shots["16"]["measurements"][30]["scale"]["weight"] = -9
    assert _json(base + "/api/v1/sync", "POST")[2]["created"] == 17
    def diagnose(i):
        return _json(review_url(base, str(i)))[2]["diagnostics"]
    assert diagnose(11)["samples"] == 11
    result = diagnose(12)
    assert result["status"] == "attention" and result["samples"] == 12
    flags = {event["kind"]: event for event in result["events"]}
    assert flags["duration"]["value"] == 30 and flags["duration"]["median"] == 20
    assert 5.5 <= flags["resistance_drop"]["start"] <= 7 <= flags["resistance_drop"]["end"]
    assert flags["resistance_drop"]["end"] <= 13
    assert diagnose(13)["samples"] == 0
    for i in (14, 15):
        assert diagnose(i)["status"] == "skipped"
    assert "scale_jump" in [e["kind"] for e in diagnose(16)["events"]]
    scan = _json(base + "/api/v1/diagnostics")[2]
    assert scan["total"] == 17 and scan["skipped"] == 2
    assert scan["attention"] == 1
    assert next(x for x in scan["items"] if x["source_shot_id"] == "12")["events"] == result["events"]
    url = review_url(base, "0")
    _post(url, _edit(_json(url)[2], {"state": "excluded"}))
    assert diagnose(12)["samples"] == 11


def test_diagnostic_window_evicts_old_shots_and_excludes_simultaneous_shots(api, db, fake_decaid, monkeypatch):
    base, _ = api
    monkeypatch.setattr(diagnostics, "WINDOW", 12)
    shots = fake_decaid.shots = {str(i): espresso(i, seconds=24 if i < 7 else 20) for i in range(14)}
    shots["14"] = espresso(14, seconds=26)
    shots["15"] = espresso(15, stamp=shots["14"]["timestamp"], seconds=26)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    scan = _json(base + "/api/v1/diagnostics")[2]
    for key in ("14", "15"):
        result = _json(review_url(base, key))[2]["diagnostics"]
        assert result["samples"] == 12
        duration = next(e for e in result["events"] if e["kind"] == "duration")
        assert duration["median"] == 20 and duration["deviation"] == 4
        assert next(x for x in scan["items"] if x["source_shot_id"] == key)["events"] == result["events"]


def test_each_sustained_low_flow_interval_survives_reindex(api, db, fake_decaid):
    base, _ = api
    shot = espresso(1)
    for start, end in [(25, 37), (43, 50), (60, 72), (90, 100)]:
        for frame in shot["measurements"][start:end + 1]:
            frame["machine"]["flow"] = 0.2
    fake_decaid.shots = {"1": shot}
    _json(base + "/api/v1/sync", "POST")
    fresh = _json(review_url(base, "1"))[2]["diagnostics"]
    db.execute("UPDATE curve_index SET rule_version='anomaly-v1', summary=json_set(summary, '$.events', json('[]'))")
    store.init_db(db)
    result = _json(review_url(base, "1"))[2]["diagnostics"]
    intervals = [(e["start"], e["end"]) for e in result["events"] if e["kind"] == "low_flow"]
    assert intervals == [(5, 7.4), (12, 14.4), (18, 20)]
    assert result == fresh
    assert _json(base + "/api/v1/diagnostics")[2]["items"][0]["events"] == result["events"]


def test_v2_upgrade_preserves_review_and_source(db_path, fake_decaid):
    with closing(store.connect(db_path)) as db:
        db.executescript(store.SCHEMA_SQL + reviews.SCHEMA_SQL)
        db.execute("PRAGMA user_version=2")
        shot = espresso(1)
        shot["workflow"]["context"]["grinderSetting"] = "00.00"
        db.execute("INSERT INTO source_shots(source_instance,source_shot_id,first_seen_at,last_seen_at) VALUES ('old','1','a','b')")
        revision = store.insert_revision(db, source_instance="old", shot_id="1", canonical_json_text=store.canonical_json(shot),
                                         canonical_hash="hash", feature_input_hash="input", shot=shot, fetched_at="now")
        db.execute("UPDATE source_shots SET current_revision_id=?,shot_timestamp=?,profile_title=?",
                   (revision, shot["timestamp"], shot["workflow"]["profile"]["title"]))
        db.execute("INSERT INTO shot_index(revision_id,context_hash,complete,setting) VALUES (?, 'legacy',1,'00.00')",
                   (revision,))
        db.execute('''INSERT INTO review_events VALUES ('old','1',1,?, '{"state":"accepted","rating":0}', 'now')''', (revision,))
        store.init_db(db)
        store.init_db(db)
        view = store.review_detail(db, "old", "1", False)
        assert db.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        assert view["version"] == 1 and view["review"]["rating"] == 0
        assert view["bean"]["grind_setting"] is None
        assert view["shot"]["workflow"]["context"]["grinderSetting"] == "00.00"
        assert view["diagnostics"]["status"] == "collecting"
        assert view["current_revision_id"] == revision
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT COUNT(*) FROM curve_index").fetchone()[0] == 1


def test_batch_activation_quick_taste_and_corrections(api, db, fake_decaid):
    base, _ = api
    url = base + "/api/v1/beans"
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    record = {"batch": "winter", "name": "耶加", "roaster": "北岸", "roast_date": (now.date() - timedelta(days=9)).isoformat(),
              "grinder": "K6", "grind_setting": "3.7", "process": "日晒", "level": "浅烘"}
    body = {"source_instance": SOURCE, "expected_version": 0, "batch": record, "active": "winter"}
    assert _post(url, {**body, "source_instance": "another"})[0] == 400
    assert _post(url, {**body, "batch": dict(record, roast_date="2026-02-31")})[0] == 400
    assert _post(url, body)[0] == 200
    assert _post(url, body)[0] == 409
    stamp = datetime.now(timezone.utc).isoformat()
    fake_decaid.shots = {"1": espresso(1, batch=None, stamp=stamp), "2": espresso(2, batch=None),
                         "3": espresso(3, batch="other", stamp=stamp)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    perform_sync(db, DecaidClient(fake_decaid.url), "second")
    assert not store.review_detail(db, "second", "1", False)["bean"]["batch"]
    current = review_url(base, "1")
    first = _json(current)[2]
    assert first["bean"]["origin"] == "automatic" and first["bean"]["age"] == 9
    assert first["advice"]["current"]["grind"] == "3.7"
    assert _json(review_url(base, "2"))[2]["bean"]["batch"] is None
    assert _json(review_url(base, "3"))[2]["bean"]["batch"] == "other"
    assert _post(url, {"source_instance": SOURCE, "expected_version": 1, "active": None})[0] == 200
    assert _json(current)[2]["bean"]["batch"] == "winter"
    original = {"state": "accepted", "note": "preserve", "dose_g": 18.3, "yield_g": 37.1, "sweetness": 4}
    assert _post(current, _edit(first, original))[0] == 200
    queue = _json(base + "/api/v1/tastings")[2]
    queued = next(row for row in queue["items"] if row["source_shot_id"] == "1")
    detail = _json(current)[2]["metrics"]
    assert queued["manual_dose_g"] == detail["manual_dose_g"] == 18.3
    assert queued["manual_yield_g"] == detail["manual_yield_g"] == 37.1
    edit = _edit(_json(current)[2], {**original, "rating": 0, "palate": ["sour"], "repeat": False})
    assert _post(current, edit)[0] == 200
    assert _post(current, edit)[0] == 409
    assert all(row["source_shot_id"] != "1" for row in _json(base + "/api/v1/tastings")[2]["items"])
    book = _json(url)[2]
    assert book["batches"][0]["rated"] == 1 and book["batches"][0]["best"]["rating"] == 0
    latest = _json(current)[2]
    assert latest["review"] == edit["review"]
    assert _post(current, _edit(latest, {**original, "coffee_batch": "other"}))[0] == 200
    assert _json(url)[2]["batches"][0]["count"] == 0
    assert _json(current)[2]["current_revision_id"] == first["current_revision_id"]


def test_golden_same_recipe_reference_ranking_and_band(api, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): espresso(i, pressure=9 - i * 0.1) for i in range(9)}
    shots["6"] = espresso(6, batch="elsewhere")
    shots["7"]["workflow"]["profile"]["steps"][0]["pressure"] = 7
    _json(base + "/api/v1/sync", "POST")
    def mark(i, **changes):
        url = review_url(base, str(i))
        return _post(url, _edit(_json(url)[2], {"golden": True, "state": "accepted", **changes}))[0]
    def get(i):
        return _json(base + f"/api/v1/source-shots/{i}/golden")[2]
    assert mark(0, golden="yes") == 400
    assert mark(0) == mark(1) == 200
    assert get(4)["count"] == 2 and not get(4)["band"]
    assert mark(2) == 200
    assert get(6)["count"] == get(7)["count"] == 0
    result = get(4)
    preview = _json(review_url(base, "4"))[2]["golden_match"]
    assert preview["similarity"] == result["comparison"]["similarity"]
    assert preview["source_shot_id"] == result["reference"]["source_shot_id"]
    assert _json(review_url(base, "6"))[2]["golden_match"] is None
    assert result["reference"]["source_shot_id"] == "2"
    assert result["count"] == 3
    assert result["nearest"][0]["source_shot_id"] == "3"
    assert result["band"][0]["pressure"][0] < 8.9 < result["band"][0]["pressure"][1]
    assert 0 < result["comparison"]["similarity"] < 100
    assert result["comparison"]["phases"]["pouring"]["pressure"] == 0.2
    assert get(2)["count"] == 2
    assert mark(1, state="excluded", golden=False) == 200
    assert get(4)["count"] == 2
    assert mark(0, issues=["sensor"], golden=False) == 200
    assert get(4)["count"] == 1
    assert _json(base + "/api/v1/history?quality=golden")[2]["total"] == 1
    assert _json(base + "/api/v1/source-shots/missing/golden")[0] == 404
    assert _json(base + "/api/v1/diagnostics", "POST")[0] == 405


def test_simultaneous_shots_scale_and_temperature(api, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): espresso(i) for i in range(15)}
    shots["12"]["timestamp"] = shots["11"]["timestamp"]
    for shot in shots.values():
        for frame in shot["measurements"]:
            frame["machine"]["targetGroupTemperature"] = 92
    for frame in shots["13"]["measurements"]:
        frame["machine"]["groupTemperature"] = 89
    shots["13"]["annotations"]["actualYield"] = 19
    for frame in shots["13"]["measurements"][26:42]:
        frame.pop("scale")
    shots["13"]["measurements"][42]["scale"]["weight"] = -6
    shots["14"]["measurements"][20]["machine"]["timestamp"] = shots["14"]["measurements"][19]["machine"]["timestamp"]
    _json(base + "/api/v1/sync", "POST")
    assert _json(review_url(base, "12"))[2]["diagnostics"]["samples"] == 11
    result = _json(review_url(base, "13"))[2]["diagnostics"]
    assert result["samples"] == 13 and result["status"] == "attention"
    assert {"scale_gap", "scale_negative", "temperature_mae", "yield_delta"} <= {e["kind"] for e in result["events"]}
    assert _json(review_url(base, "14"))[2]["diagnostics"]["status"] == "skipped"


def test_grinder_defaults_search_and_batch_trends(api, db, fake_decaid):
    base, _ = api
    url = base + "/api/v1/beans"
    roast = (datetime.now(timezone.utc).date() - timedelta(days=8)).isoformat()
    record = {"batch": "A-1", "name": "Bourbon", "grinder": "K6", "grind_setting": "3.5", "roast_date": roast}
    body = {"source_instance": SOURCE, "expected_version": 0, "batch": record, "active": "A-1"}
    assert _post(url, body, Origin="https://elsewhere.invalid")[0] == 403
    assert _post(url, body)[0] == 200
    stamp = datetime.now(timezone.utc).isoformat()
    settings = ("0", "0.0", "0,0", "0，00", "0.000", "3.5", "0.0", "0.0", "00", "00.0", "00.00", "０.０", "０，０")
    shots = fake_decaid.shots = {str(i): espresso(i, batch=None, stamp=stamp) for i in range(len(settings))}
    for shot, setting in zip(shots.values(), settings):
        shot["workflow"]["context"]["grinderSetting"] = setting
    shots["6"]["workflow"]["context"]["grinderId"] = "other"
    shots["7"]["workflow"]["context"]["coffeeName"] = "Bourbon"
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert _json(base + "/api/v1/history?q=bourbon")[2]["total"] == len(settings)
    assert _json(base + "/api/v1/history?quality=tasting")[2]["total"] == len(settings)
    current = review_url(base, "1")
    view = _json(current)[2]
    assert view["bean"]["grind_setting"] == view["advice"]["current"]["grind"] == "3.5"
    trend = view["report"]["trend"]
    assert trend["scope"] == "recipe" and trend["points"][-1]["inferred_grind"]
    assert trend["points"][-1]["setting"] == "3.5"
    assert {item["grind_setting"] for item in _json(url)[2]["batches"][0]["items"] if item["grinder"] == "K6"} == {"3.5"}
    other = _json(review_url(base, "6"))[2]
    assert other["bean"]["grinder"] == "other" and not other["bean"]["grind_setting"]
    assert _json(review_url(base, "7"))[2]["bean"]["batch"] is None
    assert _post(url, dict(body, batch=dict(record, grind_setting="3.8"), expected_version=1))[0] == 200
    assert _json(current)[2]["bean"]["grind_setting"] == "3.5"
    batch = _json(url)[2]["batches"][0]
    assert batch["grind_setting"] == "3.8"
    assert batch["ages"][0]["common_setting"] == "3.5"
    assert batch["profiles"][0]["duration_seconds"] == 20
    assert _post(current, _edit(view, {"state": "accepted", "grind_setting": "0"}))[0] == 200
    saved = _json(current)[2]
    assert saved["bean"]["grind_setting"] == "0"
    point = saved["report"]["trend"]["points"][-1]
    assert point["setting"] == "0" and not point["inferred_grind"]


def test_reference_eligibility_changes_follow_review_and_source(api, db, fake_decaid):
    base, _ = api
    fake_decaid.shots = {"1": espresso(1, batch=None), "2": espresso(2), "3": espresso(3)}
    fake_decaid.shots["3"]["workflow"]["profile"]["title"] = "Cleaning/Forward flush"
    _json(base + "/api/v1/sync", "POST")
    favorite = {"state": "accepted", "golden": True}
    for i in (1, 3):
        url = review_url(base, str(i))
        assert _post(url, _edit(_json(url)[2], favorite))[0] == 400
    url = review_url(base, "1")
    assert _post(url, _edit(_json(url)[2], dict(favorite, coffee_batch="lot")))[0] == 200
    assert _json(review_url(base, "2"))[2]["golden_match"] is not None
    fake_decaid.shots["1"]["workflow"]["context"]["targetYield"] = 46
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert _json(url)[2]["state"] == "stale"
    assert _json(review_url(base, "2"))[2]["golden_match"] is None


def test_golden_duration_deltas_use_recorded_phases(api, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {"1": espresso(1), "2": espresso(2, seconds=21), "3": espresso(3)}
    for frame in shots["2"]["measurements"][10:15] + shots["3"]["measurements"][:15]:
        frame["machine"]["state"]["substate"] = "pouring"
    _json(base + "/api/v1/sync", "POST")
    url = review_url(base, "1")
    assert _post(url, _edit(_json(url)[2], {"state": "accepted", "golden": True}))[0] == 200
    comparison = _json(base + "/api/v1/source-shots/2/golden")[2]["comparison"]
    assert comparison["seconds"] == 20
    assert comparison["duration_delta_seconds"] == {"duration": 1, "preinfusion": -1, "pouring": 2}
    missing = _json(base + "/api/v1/source-shots/3/golden")[2]["comparison"]
    assert missing["duration_delta_seconds"]["preinfusion"] is None


def test_golden_channel_coverage_and_elapsed_alignment():
    reference = golden._grid(espresso(1))
    shot = espresso(2, pressure=8)
    for frame in shot["measurements"]:
        frame.pop("scale")
    result = golden.compare(golden._grid(shot), reference)
    assert result["channels"] == {"pressure": 50, "flow": 100, "group_temperature": 100}
    assert result["phase_similarity"]["pouring"] == 75
    assert "weight" not in result["metrics"]
    assert golden.compare(reference, golden._grid(espresso(3, seconds=6))) is None
    del shot["measurements"][20:55]
    assert golden.compare(reference, golden._grid(shot)) is None
    assert len(golden._band([reference[:145], reference, reference, reference])) == len(reference)
