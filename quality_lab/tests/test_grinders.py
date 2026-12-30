from contextlib import closing

from quality_lab import batches, beans, diagnostics, experiments, grinders, llm, notify, reviews, sessions, store
from quality_lab.client import DecaidClient
from quality_lab.sync import perform_sync
from test_api_cli import SOURCE, _json, api
from test_lab import espresso
from test_prediction import label
from test_reviews import _post


def test_v8_upgrade_preserves_and_reuses_grinders(db_path, fake_decaid):
    with closing(store.connect(db_path)) as db:
        db.executescript(store.SCHEMA_SQL + reviews.SCHEMA_SQL + diagnostics.SCHEMA_SQL + beans.SCHEMA_SQL
                         + batches.SCHEMA_SQL + experiments.SCHEMA_SQL + notify.SCHEMA_SQL + sessions.SCHEMA_SQL
                         + llm.SCHEMA_SQL)
        db.execute('PRAGMA user_version=8')
        fake_decaid.shots = {'1': espresso(1, batch=None)}
        perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
        label(db, 1, 8, grinder='K6', grind_setting='0')
        before = reviews.events(db, SOURCE, '1')
        book = beans.save(db, SOURCE, dict(source_instance=SOURCE, expected_version=0, active='A',
                                           batch=dict(batch='A', name='水洗', grinder='磨豆机 B')))
    with closing(store.connect(db_path)) as db:
        store.init_db(db)
        store.init_db(db)
        assert db.execute('PRAGMA user_version').fetchone()[0] == 9 == store.SCHEMA_VERSION
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        assert not db.execute('SELECT * FROM grinder_profiles').fetchall()
        assert reviews.events(db, SOURCE, '1') == before
        assert beans.book(db, SOURCE) == book
        assert grinders.catalog(db, SOURCE)['items'] == [
            dict(name='K6', count=1, favorite=False), dict(name='磨豆机 B', count=0, favorite=False)]


def test_grinder_picker_reuses_current_names_and_isolates_sources(api, db, fake_decaid):
    base, server = api
    url = base + '/api/v1/grinder-profiles'
    shots = fake_decaid.shots = {str(i): espresso(i, batch=None) for i in range(6)}
    for key, name in enumerate([' K6 ', 'corrected', 'deleted', 'x' * 121, 'bad\nname']):
        shots[str(key)]['workflow']['context']['grinderModel'] = name
    shots['5']['workflow']['context']['grinderId'] = 'DF64'
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    label(db, 1, 7, grinder='K6', grind_setting='0')
    db.execute("UPDATE source_shots SET soft_deleted_at='now' WHERE source_shot_id='2'")
    book = beans.save(db, SOURCE, dict(source_instance=SOURCE, expected_version=0, active=None,
                                       batch=dict(batch='A', name='瑰夏', grinder='K6')))
    k6 = dict(name='K6', count=2, favorite=False)
    df64 = dict(name='DF64', count=1, favorite=False)
    assert _json(url)[2] == dict(source_instance=SOURCE, items=[k6, df64])
    change = dict(source_instance=SOURCE, name='DF64', favorite=True)
    for _ in range(2):
        assert _post(url, change) == (200, dict(source_instance=SOURCE, items=[dict(df64, favorite=True), k6]))
    assert _post(url, dict(change, name='手磨'))[0] == 200
    server._target = (server.config.base_url, 'other')
    assert _json(url)[2] == dict(source_instance='other', items=[])
    assert _post(url, change)[0] == 400
    server._target = (server.config.base_url, SOURCE)
    assert _json(url)[2]['items'][1] == dict(name='手磨', count=0, favorite=True)
    for name in ('手磨', 'DF64', 'DF64'):
        assert _post(url, dict(change, name=name, favorite=False))[0] == 200
    assert _json(url)[2]['items'] == [k6, df64]
    assert reviews.current(db, SOURCE, '1')['review']['grind_setting'] == '0'
    assert beans.book(db, SOURCE) == book
    assert all(request['method'] == 'GET' for request in fake_decaid.requests)


def test_resync_uses_updated_source_grinder_when_manual_review_is_stale(db, fake_decaid):
    fake_decaid.shots = {'1': espresso(1, batch=None)}
    client = DecaidClient(fake_decaid.url)
    perform_sync(db, client, SOURCE)
    label(db, 1, 7, grinder='K6')
    fake_decaid.shots['1']['workflow']['context']['grinderModel'] = 'C40'
    perform_sync(db, client, SOURCE)
    assert grinders.catalog(db, SOURCE)['items'] == [dict(name='C40', count=1, favorite=False)]


def test_grinder_favorites_guard_writes_and_validate_names(api):
    base, _ = api
    url = base + '/api/v1/grinder-profiles'
    body = dict(source_instance=SOURCE, name='K6', favorite=True)
    assert _post(url, body, Origin='https://elsewhere.invalid')[0] == 403
    for name in ('', ' ', ' K6', 'a\nb', 'a' * 121, 1, None):
        assert _post(url, dict(body, name=name))[0] == 400
    for payload in ({}, [], dict(body, extra=0), dict(body, favorite=1), dict(body, favorite='false')):
        assert _post(url, payload)[0] == 400
    assert _json(url)[2]['items'] == []
    assert _post(url, dict(body, name='磨' * 120))[0] == 200
