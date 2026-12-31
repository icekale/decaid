from contextlib import closing

from quality_lab import batches, beans, diagnostics, experiments, grinders, llm, notify, reviews, sessions, store
from quality_lab.client import DecaidClient
from quality_lab.incremental import IncrementalSync
from quality_lab.sync import perform_sync
from test_api_cli import SOURCE, _json, api
from test_insights import review_url
from test_lab import espresso
from test_prediction import label
from test_reviews import _post


def test_v8_upgrade_preserves_and_reuses_grinders(db_path, fake_decaid):
    with closing(store.connect(db_path)) as db:
        db.executescript(store.SCHEMA_SQL + reviews.SCHEMA_SQL + diagnostics.SCHEMA_SQL + beans.SCHEMA_SQL
                         + batches.SCHEMA_SQL + experiments.SCHEMA_SQL + notify.SCHEMA_SQL + sessions.SCHEMA_SQL
                         + llm.SCHEMA_SQL)
        db.execute('DROP TABLE grinder_profiles')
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
        assert db.execute('PRAGMA user_version').fetchone()[0] == store.SCHEMA_VERSION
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
    assert _json(url)[2] == dict(source_instance=SOURCE, default=None, items=[k6, df64])
    change = dict(source_instance=SOURCE, name='DF64', favorite=True)
    for _ in range(2):
        assert _post(url, change) == (200, dict(source_instance=SOURCE, default=None, items=[dict(df64, favorite=True), k6]))
    assert _post(url, dict(change, name='手磨'))[0] == 200
    server._target = (server.config.base_url, 'other')
    assert _json(url)[2] == dict(source_instance='other', default=None, items=[])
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


def test_default_picker_pins_switches_and_only_clears_the_named_model(api):
    base, server = api
    url = base + '/api/v1/grinder-profiles'
    choice = dict(source_instance=SOURCE, name='K6', default=True)
    for invalid in (dict(choice, default=1), dict(choice, favorite=True), dict(choice, name=' K6'),
                    dict(choice, source_instance='other')):
        assert _post(url, invalid)[0] == 400
    assert _post(url, choice, Origin='https://elsewhere.invalid')[0] == 403
    for _ in range(2):
        assert _post(url, choice) == (200, dict(source_instance=SOURCE, default='K6',
                                               items=[dict(name='K6', count=0, favorite=True)]))
    server._target = (server.config.base_url, 'other')
    assert _json(url)[2]['default'] is None
    server._target = (server.config.base_url, SOURCE)
    assert _post(url, dict(choice, name='ZP6'))[1]['items'][0]['name'] == 'ZP6'
    assert _post(url, dict(choice, default=False))[1]['default'] == 'ZP6'
    cleared = _post(url, dict(choice, name='ZP6', default=False))[1]
    assert cleared['default'] is None and len(cleared['items']) == 2
    assert _post(url, choice)[1]['default'] == 'K6'
    assert _post(url, dict(source_instance=SOURCE, name='K6', favorite=False))[1]['default'] is None


def test_default_follows_shot_time_across_offline_switches_and_syncs(api, db, fake_decaid, monkeypatch):
    base, _ = api
    url = base + '/api/v1/grinder-profiles'
    client = DecaidClient(fake_decaid.url)
    shots = fake_decaid.shots = {'0': espresso(0, stamp='2026-01-01T09:00Z')}
    perform_sync(db, client, SOURCE)
    for minute, name, enabled in [('00', 'K6', True), ('10', 'ZP6', True), ('20', 'ZP6', False)]:
        monkeypatch.setattr(grinders, 'utc_now_iso', lambda: f'2026-01-01T09:{minute}:00.000000Z')
        assert _post(url, dict(source_instance=SOURCE, name=name, default=enabled))[0] == 200
    times = ['08:59Z', '17:00+08:00', '09:10Z', '09:20Z', '09:15', '09:05Z']
    for i, time in enumerate(times, 1):
        shots[str(i)] = espresso(i, stamp='2026-01-01T' + time, batch=None)
    shots['6']['workflow']['profile']['title'] = 'Cleaning/Forward flush'
    assert IncrementalSync(client, SOURCE).poll(db)['created'] == 6
    assert [beans.detail(db, SOURCE, str(i))['grinder'] for i in range(7)] == [
        None, None, 'K6', 'ZP6', None, None, None]
    view = _json(review_url(base, '2'))[2]
    assert view['bean']['grinder_default'] and view['bean']['grind_setting'] is None
    assert view['advice']['current']['grinder'] == 'K6'
    assert view['shot']['workflow'] == shots['2']['workflow']
    assert view['state'] == 'pending' and view['version'] == 0 and not view['history']
    assert _json(base + '/api/v1/history?q=K6')[2]['items'][0]['grinder'] == 'K6'
    label(db, 2, 8, grinder='手磨')
    assert beans.detail(db, SOURCE, '2')['grinder'] == '手磨'
    assert not beans.detail(db, SOURCE, '2')['grinder_default']
    label(db, 2, 9)
    assert beans.detail(db, SOURCE, '2')['grinder'] == 'K6'
    removed = shots.pop('3')
    perform_sync(db, client, SOURCE)
    shots['3'] = dict(removed, timestamp='2026-01-01T09:25Z')
    assert perform_sync(db, client, SOURCE)['restored'] == 1
    assert beans.detail(db, SOURCE, '3')['grinder'] == 'ZP6'
    perform_sync(db, client, 'other')
    assert beans.detail(db, 'other', '2')['grinder'] is None


def test_default_respects_source_and_linked_bean_and_keeps_dial_separate(db, fake_decaid):
    grinders.save(db, SOURCE, dict(source_instance=SOURCE, name='K6', default=True))
    beans.save(db, SOURCE, dict(source_instance=SOURCE, expected_version=0, active='A',
                               batch=dict(batch='A', name='日晒', grinder='ZP6', grind_setting='4')))
    shots = fake_decaid.shots = {str(i): espresso(i, batch=None, stamp='2099-01-01T11:00Z') for i in range(4)}
    shots['1']['workflow']['context'].update(grinderModel='DF64', grinderId='id1')
    shots['2']['workflow']['context'].update(grinderId='id2')
    shots['3']['workflow']['context'].update(beanBatchId='other', grinderSetting='2.5')
    client = DecaidClient(fake_decaid.url)
    assert perform_sync(db, client, SOURCE)['created'] == 4
    results = [beans.detail(db, SOURCE, str(i)) for i in range(4)]
    assert [(item['grinder'], item['grind_setting'], item['grinder_default']) for item in results] == [
        ('ZP6', '4', False), ('DF64', None, False), ('id2', None, False), ('K6', '2.5', True)]
    shots['3']['workflow']['context']['grinderModel'] = 'C40'
    perform_sync(db, client, SOURCE)
    assert beans.detail(db, SOURCE, '3')['grinder'] == 'C40'
    assert not beans.detail(db, SOURCE, '3')['grinder_default']
    label(db, 1, 7, grinder='手磨')
    assert beans.detail(db, SOURCE, '1')['grinder'] == '手磨'


def test_v9_upgrade_keeps_favorites_and_existing_shots_without_a_default(db_path, fake_decaid):
    client = DecaidClient(fake_decaid.url)
    fake_decaid.shots = {'1': espresso(1, stamp='2099-01-01T12:00Z')}
    with closing(store.connect(db_path)) as db:
        store.init_db(db)
        db.execute('INSERT INTO grinder_profiles VALUES (?, ?)', (SOURCE, 'K6'))
        perform_sync(db, client, SOURCE)
        label(db, 1, 8)
        original = reviews.events(db, SOURCE, '1')
        db.executescript('''DROP VIEW lab_shots;
                            DROP TABLE grinder_links;
                            DROP TABLE grinder_defaults;
                            CREATE VIEW lab_shots AS SELECT *, grinder AS mill FROM current_reviews;
                            PRAGMA user_version=9;''')
    with closing(store.connect(db_path)) as db:
        store.init_db(db)
        assert grinders.catalog(db, SOURCE) == dict(source_instance=SOURCE, default=None,
                                                   items=[dict(name='K6', count=0, favorite=True)])
        grinders.save(db, SOURCE, dict(source_instance=SOURCE, name='K6', default=True))
        store.init_db(db)
        fake_decaid.shots['2'] = espresso(2, stamp='2099-01-01T12:10Z')
        assert perform_sync(db, client, SOURCE)['created'] == 1
        assert beans.detail(db, SOURCE, '1')['grinder'] is None
        assert reviews.events(db, SOURCE, '1') == original
        assert beans.detail(db, SOURCE, '2')['grinder'] == 'K6'
        assert db.execute('PRAGMA user_version').fetchone()[0] == store.SCHEMA_VERSION
        assert not db.execute('PRAGMA foreign_key_check').fetchall()


def test_previous_settings_follow_extraction_time_and_late_reviews(api, db, fake_decaid):
    base, _ = api
    grinders.save(db, SOURCE, dict(source_instance=SOURCE, name='K6', default=True))
    client = DecaidClient(fake_decaid.url)
    shots = fake_decaid.shots = {'9': espresso(9, stamp='2099-01-01T09:00Z')}
    shots['9']['workflow']['context'].update(grinderSetting='3,50')
    perform_sync(db, client, SOURCE)
    for key, time in [(1, '09:10Z'), (2, '17:05+08:00'), (3, '09:11Z'), (4, '09:10Z')]:
        shots[str(key)] = espresso(key, stamp='2099-01-01T' + time)
    shots['1']['workflow']['context'].update(grinderSetting='0.00')
    shots['3']['workflow']['context'].update(grinderSetting='7')
    shots['4']['workflow']['context'].update(grinderSetting='6')
    assert IncrementalSync(client, SOURCE).poll(db)['created'] == 4
    url = review_url(base, '1')
    view = _json(url)[2]
    assert view['bean']['previous_grind_settings'] == {'K6': '3,50'}
    assert view['bean']['grinder_default'] and view['bean']['grind_setting'] is None
    assert not view['advice']['current']['grind'] and not view['history']
    assert view['shot']['workflow']['context']['grinderSetting'] == '0.00'
    label(db, 2, 8, grind_setting='0')
    label(db, 1, 8)
    assert _json(url)[2]['bean']['previous_grind_settings'] == {'K6': '0'}
    assert reviews.current(db, SOURCE, '1')['review'] == dict(state='accepted', rating=8)
    assert beans.detail(db, SOURCE, '3')['previous_grind_settings'] == {}
    label(db, 1, 8, grind_setting='B-2')
    assert _json(url)[2]['bean']['previous_grind_settings'] == {}
    shots['5'] = espresso(5, stamp='2099-01-01T09:10:30Z')
    perform_sync(db, client, SOURCE)
    assert beans.detail(db, SOURCE, '5')['previous_grind_settings'] == {}
    label(db, 4, 8, grind_setting='B-2')
    assert beans.detail(db, SOURCE, '5')['previous_grind_settings'] == {'K6': 'B-2'}


def test_previous_settings_isolate_grinders_sources_and_skip_unusable_readings(db, fake_decaid):
    shots = fake_decaid.shots = {str(i): espresso(i) for i in range(11)}
    for key, shot in shots.items():
        shot['workflow']['context'].update(grinderModel='K6', grinderSetting=key)
    shots['1']['workflow']['context'].update(grinderModel='ZP6')
    shots['7']['workflow']['profile']['title'] = 'Cleaning/Forward flush'
    shots['8']['workflow']['context'].pop('grinderSetting')
    shots['9'] = espresso(9, stamp='2026-01-19T12:00')
    shots['10'] = espresso(10)
    client = DecaidClient(fake_decaid.url)
    perform_sync(db, client, SOURCE)
    perform_sync(db, client, 'other')
    label(db, 2, 8, grind_setting='A')
    label(db, 2, 8, source='other', grind_setting='B')
    label(db, 3, 8, grinder='C40')
    label(db, 4, 8, issues=['sensor'])
    label(db, 5, 8, grind_setting='stale')
    shots['5']['workflow']['context']['grinderSetting'] = 'new'
    del shots['6']
    perform_sync(db, client, SOURCE)
    assert beans.detail(db, SOURCE, '8')['previous_grind_settings'] == {'K6': 'A', 'ZP6': '1'}
    assert beans.detail(db, SOURCE, '9')['previous_grind_settings'] == {}
    label(db, 8, 7, grinder='C40', grind_setting='0')
    assert beans.detail(db, SOURCE, '10')['previous_grind_settings'] == {'K6': 'A', 'ZP6': '1', 'C40': '0'}


def test_bean_dial_takes_priority_without_becoming_a_recorded_setting(db, fake_decaid):
    beans.save(db, SOURCE, dict(source_instance=SOURCE, expected_version=0, active='A',
                               batch=dict(batch='A', name='日晒', grinder='K6', grind_setting='4')))
    shots = fake_decaid.shots = {str(i): espresso(i, stamp=f'2099-01-01T10:0{i}Z', batch=None) for i in range(3)}
    shots['0']['workflow']['context'].update(grinderModel='K6', grinderSetting='2.5')
    shots['2']['workflow']['context'].update(grinderModel='K6', beanBatchId='other')
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    linked = beans.detail(db, SOURCE, '1')
    assert linked['grind_setting'] == '4' and linked['previous_grind_settings'] == {}
    assert beans.detail(db, SOURCE, '2')['previous_grind_settings'] == {'K6': '2.5'}


def test_link_history_uses_only_recorded_dials_and_preserves_reviews(api, db, fake_decaid):
    base, _ = api
    url = base + '/api/v1/grinder-profiles'
    client = DecaidClient(fake_decaid.url)
    shots = fake_decaid.shots = {str(i): espresso(i) for i in range(14)}
    for shot in shots.values():
        shot['workflow']['context']['grinderSetting'] = '3,50'
    shots['1']['workflow']['context'].pop('grinderSetting')
    shots['2']['workflow']['context'].update(grinderSetting='0.00')
    shots['3']['workflow']['context'].update(grinderId='DF64')
    shots['4']['workflow']['profile']['title'] = '清洁/循环5次'
    shots['5']['workflow']['profile']['title'] = '  '
    shots['10'] = espresso(10, seconds=2)
    shots['10']['workflow']['context']['grinderSetting'] = 'B'
    shots['13']['workflow']['context'].pop('grinderSetting')
    perform_sync(db, client, SOURCE)
    perform_sync(db, client, 'other')
    label(db, 1, 8, grind_setting='0')
    label(db, 6, 8, grinder='C40')
    label(db, 7, None, state='excluded')
    label(db, 8, 6)
    shots['8']['workflow']['context']['grinderSetting'] = '2'
    del shots['9']
    perform_sync(db, client, SOURCE)
    db.execute('INSERT INTO grinder_links VALUES (?, ?, ?)', (SOURCE, '11', 'Original'))
    assert 'history' not in _json(url)[2]
    choice = dict(source_instance=SOURCE, name='K6', default=True)
    preview = _post(url, choice)[1]['history']
    assert preview['count'] == 4
    assert _json(url)[2]['history'] == preview
    assert beans.detail(db, SOURCE, '0')['grinder'] is None
    before = reviews.events(db, SOURCE, '1')
    request = dict(source_instance=SOURCE, name='K6', link_history=preview['token'])
    status, result = _post(url, request)
    assert status == 200 and result['linked_count'] == 4 and 'history' not in result
    assert result['items'][0] == dict(name='K6', count=4, favorite=True)
    assert _post(url, request)[0] == 409
    assert reviews.events(db, SOURCE, '1') == before
    assert not reviews.events(db, SOURCE, '0')
    assert beans.detail(db, SOURCE, '1')['grind_setting'] == '0'
    assert beans.detail(db, SOURCE, '13')['previous_grind_settings']['K6'] == '3,50'
    assert _post(url, dict(choice, name='ZP6'))[0] == 200
    perform_sync(db, client, SOURCE)
    assert dict(db.execute('SELECT source_shot_id, name FROM grinder_links WHERE source_instance=?', (SOURCE,))) == {
        '0': 'K6', '1': 'K6', '10': 'K6', '11': 'Original', '12': 'K6'}
    assert beans.detail(db, 'other', '0')['grinder'] is None
    shots['0']['workflow']['context']['grinderModel'] = 'Later'
    perform_sync(db, client, SOURCE)
    assert beans.detail(db, SOURCE, '0')['grinder'] == 'Later'
    assert all(request['method'] == 'GET' for request in fake_decaid.requests)


def test_link_history_rechecks_default_source_and_preview_before_writing(api, db, fake_decaid):
    base, _ = api
    url = base + '/api/v1/grinder-profiles'
    shots = fake_decaid.shots = {str(i): espresso(i) for i in range(2)}
    for shot in shots.values():
        shot['workflow']['context']['grinderSetting'] = '18'
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    choice = dict(source_instance=SOURCE, name='K6', default=True)
    preview = _post(url, choice)[1]['history']
    change = dict(source_instance=SOURCE, name='K6', link_history=preview['token'])
    for bad in (dict(change, source_instance='other'), dict(change, default=True), dict(change, link_history=True)):
        assert _post(url, bad)[0] == 400
    assert _post(url, change, Origin='https://elsewhere.invalid')[0] == 403
    assert _post(url, dict(choice, name='ZP6'))[0] == 200
    assert _post(url, change)[0] == 409
    assert _post(url, dict(change, name='ZP6'))[0] == 409
    assert _post(url, dict(choice, name='ZP6', default=False))[0] == 200
    assert _post(url, change)[0] == 409
    assert _post(url, choice)[0] == 200
    label(db, 1, 9, grind_setting='19')
    assert _post(url, change)[0] == 409
    assert not db.execute('SELECT * FROM grinder_links').fetchall()
    assert _json(url)[2]['history']['count'] == 2


def test_history_skips_inferred_bean_setting_without_a_grinder(db, fake_decaid):
    beans.save(db, SOURCE, dict(source_instance=SOURCE, expected_version=0, active='A',
                               batch=dict(batch='A', name='日晒', grind_setting='4')))
    fake_decaid.shots = {'1': espresso(1, stamp='2099-01-01T10:00Z', batch=None)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    shot = beans.detail(db, SOURCE, '1')
    assert shot['grinder'] is None and shot['grind_setting'] == '4'
    result = grinders.save(db, SOURCE, dict(source_instance=SOURCE, name='K6', default=True))
    assert 'history' not in result
