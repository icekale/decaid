from contextlib import closing

from quality_lab import beans, grinders, reviews, store
from quality_lab.client import DecaidClient
from quality_lab.incremental import IncrementalSync
from quality_lab.sync import perform_sync
from test_api_cli import SOURCE, _json, api
from test_lab import espresso
from test_prediction import label


def test_shared_dial_names_reach_pickers_and_update_between_shots(api, db, fake_decaid):
    base, _ = api
    fake_decaid.shots = {"1": espresso(1, batch=None)}
    fake_decaid.catalogs["beans"] = [dict(id="a", name="花魁", roaster="A")]
    fake_decaid.catalogs["grinders"] = [dict(id="m", model="K6")]
    fake_decaid.dial_catalog = {
        "a" * 32: dict(bags=["花魁", "水洗"], grinders=["K6", "手磨"]),
        "b" * 32: dict(bags=["水洗"], grinders=["手磨"]),
    }
    assert _json(base + "/api/v1/sync", "POST")[2]["created"] == 1
    book = _json(base + "/api/v1/beans")[2]
    assert book["unbatched"] == [dict(name="花魁", roaster="A"), dict(name="水洗", dial=True)]
    assert not book["batches"] and book["active"] is None
    picker = _json(base + "/api/v1/grinder-profiles")[2]
    assert picker["items"] == [dict(name="K6", decaid=True, favorite=False, count=0),
                               dict(name="手磨", dial=True, favorite=False, count=0)]
    assert picker["default"] is None
    assert not beans.book(db, "other")["unbatched"] and not grinders.catalog(db, "other")["items"]
    assert not beans.detail(db, SOURCE, "1")["grinder"]
    grinders.save(db, SOURCE, dict(source_instance=SOURCE, name="手磨", default=True))
    beans.save(db, SOURCE, dict(source_instance=SOURCE, expected_version=0, active="lot",
                                batch=dict(batch="lot", name="水洗")))
    worker = IncrementalSync(DecaidClient(fake_decaid.url), SOURCE)
    worker.poll(db)
    del fake_decaid.dial_catalog["a" * 32]
    fake_decaid.dial_catalog["b" * 32]["bags"].append("日晒")
    summary = worker.poll(db)
    assert summary["catalog_changed"] and summary["not_modified"] and summary["processed"] == 0
    assert fake_decaid.dial_validators[-1]
    assert beans.book(db, SOURCE)["unbatched"] == [dict(name="花魁", roaster="A"), dict(name="日晒", dial=True)]
    writes = db.total_changes
    assert not worker.poll(db).get("catalog_changed") and db.total_changes == writes
    fake_decaid.dial_catalog.clear()
    assert worker.poll(db)["catalog_changed"]
    assert beans.book(db, SOURCE)["unbatched"] == [dict(name="花魁", roaster="A")]
    assert beans.book(db, SOURCE)["active"] == "lot"
    picker = grinders.catalog(db, SOURCE)
    assert picker["default"] == "手磨" and picker["items"][0] == dict(name="手磨", favorite=True, count=0)
    assert not beans.detail(db, SOURCE, "1")["grinder"]
    assert all(req["method"] == "GET" for req in fake_decaid.requests)


def test_dial_catalog_failure_keeps_pair_and_full_sync_cannot_stale_incremental_cache(db, fake_decaid):
    worker = IncrementalSync(DecaidClient(fake_decaid.url), SOURCE)
    original = {"a" * 32: dict(bags=["日晒"], grinders=["K6"])}
    fake_decaid.dial_catalog = original
    worker.poll(db)
    fake_decaid.dial_catalog = {}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert not beans.book(db, SOURCE)["unbatched"]
    fake_decaid.dial_catalog = original
    assert worker.poll(db)["catalog_changed"]
    for invalid in ([], {"a" * 32: dict(bags=[], grinders=["bad\nname"])},
                    {"a" * 32: dict(bags=[], grinders="model")}, {"a" * 32: dict(bags=[])}):
        fake_decaid.dial_catalog = invalid
        assert worker.poll(db)["status"] == "ok"
        assert beans.book(db, SOURCE)["unbatched"] == [dict(name="日晒", dial=True)]
        assert grinders.catalog(db, SOURCE)["items"][0]["name"] == "K6"
    fake_decaid.catalog_errors["dial"] = 404
    fake_decaid.catalogs["beans"] = [dict(id="b", name="新豆")]
    assert perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)["status"] == "ok"
    assert beans.book(db, SOURCE)["unbatched"] == [dict(name="新豆"), dict(name="日晒", dial=True)]


def test_full_sync_includes_unused_profiles_without_inventing_shot_links(api, db, fake_decaid):
    base, _ = api
    fake_decaid.shots = {"1": espresso(1, batch=None)}
    fake_decaid.catalogs["beans"] = [dict(id="a", name="花魁", roaster="烘焙商", processing="日晒", notes="private"),
                                      dict(id="b", name="旧豆", archived=True)]
    fake_decaid.catalogs["grinders"] = [dict(id="m", model="K6", notes="private"), dict(id="x", model="K6")]
    assert _json(base + "/api/v1/sync", "POST")[2]["created"] == 1
    book = _json(base + "/api/v1/beans")[2]
    assert book["unbatched"] == [dict(name="花魁", roaster="烘焙商", process="日晒")]
    assert not book["batches"] and book["active"] is None
    picker = _json(base + "/api/v1/grinder-profiles")[2]
    assert picker["items"] == [dict(name="K6", count=0, favorite=False, decaid=True)]
    assert picker["default"] is None
    assert beans.detail(db, SOURCE, "1")["name"] is None
    assert beans.detail(db, SOURCE, "1")["grinder"] is None
    assert not beans.book(db, "other")["unbatched"]
    assert not grinders.catalog(db, "other")["items"]
    assert all("private" not in row[0] for row in db.execute("SELECT details FROM source_catalog"))
    assert all(req["method"] == "GET" for req in fake_decaid.requests)


def test_incremental_catalog_only_refresh_preserves_recorded_labels_and_local_edits(db, fake_decaid):
    shots = fake_decaid.shots = {str(i): espresso(i) for i in range(1, 4)}
    shots["1"]["workflow"]["context"].update(grinderId="m")
    shots["2"]["workflow"]["context"].update(grinderId="m", grinderModel="原机", coffeeName="原豆", coffeeRoaster="A")
    shots["3"]["workflow"]["context"].update(grinderModel="m")
    worker = IncrementalSync(DecaidClient(fake_decaid.url), SOURCE)
    worker.poll(db)
    label(db, 1, 8)
    events = reviews.events(db, SOURCE, "1")
    fake_decaid.catalogs["beans"] = [dict(id="a", name="耶加", roaster="B")]
    fake_decaid.catalogs["bean-batches"] = [dict(id="lot", beanId="a", roastDate="2026-01-01T00:00:00Z", roastLevel="浅")]
    fake_decaid.catalogs["grinders"] = [dict(id="m", model="K6")]
    worker.next_id_check = 0
    result = worker.poll(db)
    assert result["catalog_changed"] and result["not_modified"] and not result["processed"]
    writes = db.total_changes
    worker.next_id_check = 0
    assert not worker.poll(db).get("catalog_changed") and db.total_changes == writes
    book = beans.book(db, SOURCE)
    lot, = book["batches"]
    assert lot["decaid"] and lot["name"] == "耶加" and lot["count"] == 3 and lot["level"] == "浅"
    assert not book["unbatched"] and not book["active"]
    first = beans.detail(db, SOURCE, "1")
    assert (first["name"], first["roaster"], first["age"], first["grinder"]) == ("耶加", "B", 10, "K6")
    second = beans.detail(db, SOURCE, "2")
    assert (second["name"], second["roaster"], second["grinder"]) == ("原豆", "A", "原机")
    assert beans.detail(db, SOURCE, "3")["grinder"] == "m"
    beans.save(db, SOURCE, dict(source_instance=SOURCE, expected_version=0, active="lot", batch=dict(batch="lot", name="本地")))
    grinders.save(db, SOURCE, dict(source_instance=SOURCE, name="K6", default=True))
    fake_decaid.catalogs["beans"][0]["name"] = "改名"
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert beans.detail(db, SOURCE, "1")["name"] == "本地"
    assert beans.book(db, SOURCE)["active"] == "lot"
    assert grinders.catalog(db, SOURCE)["items"][0] == dict(name="K6", count=1, favorite=True, decaid=True)
    assert reviews.events(db, SOURCE, "1") == events
    assert store.get_source_shot_detail(db, SOURCE, "1")["shot"] == shots["1"]


def test_per_list_failure_keeps_last_good_data_and_empty_list_clears_only_one_source(db, fake_decaid):
    class Client(DecaidClient):
        def get_catalog(self, kind):
            assert not db.in_transaction
            return super().get_catalog(kind)

    client = Client(fake_decaid.url)
    fake_decaid.catalogs["beans"] = [dict(id="a", name="水洗")]
    fake_decaid.catalogs["grinders"] = [dict(id="m", model="K6")]
    for source in (SOURCE, "other"):
        perform_sync(db, client, source)
    fake_decaid.catalog_errors = {"beans": 404, "bean-batches": 503}
    fake_decaid.catalogs["grinders"] = [dict(id="m", model="C40")]
    fake_decaid.shots["1"] = espresso(1, batch=None)
    assert perform_sync(db, client, SOURCE)["created"] == 1
    assert beans.book(db, SOURCE)["unbatched"] == [{"name": "水洗"}]
    assert grinders.catalog(db, SOURCE)["items"][0]["name"] == "C40"
    fake_decaid.catalog_errors.clear()
    fake_decaid.catalogs["beans"] = [{"id": "broken"}]
    fake_decaid.catalogs["grinders"] = []
    assert perform_sync(db, client, SOURCE)["status"] == "ok"
    assert beans.book(db, SOURCE)["unbatched"] == [{"name": "水洗"}]
    assert grinders.catalog(db, SOURCE)["items"] == []
    assert grinders.catalog(db, "other")["items"][0]["name"] == "K6"


def test_v10_upgrade_keeps_local_book_reviews_and_grinder_defaults(db_path, fake_decaid):
    with closing(store.connect(db_path)) as db:
        store.init_db(db)
        fake_decaid.shots = {"1": espresso(1)}
        perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
        label(db, 1, 7)
        before = reviews.events(db, SOURCE, "1")
        beans.save(db, SOURCE, dict(source_instance=SOURCE, expected_version=0, active="lot", batch=dict(batch="lot", name="本地")))
        grinders.save(db, SOURCE, dict(source_instance=SOURCE, name="K6", default=True))
        db.executescript("DROP TABLE source_catalog; PRAGMA user_version=10;")
    with closing(store.connect(db_path)) as db:
        store.init_db(db)
        store.init_db(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 11
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert reviews.events(db, SOURCE, "1") == before
        assert beans.detail(db, SOURCE, "1")["name"] == "本地"
        assert beans.book(db, SOURCE)["active"] == "lot"
        assert grinders.catalog(db, SOURCE)["default"] == "K6"
