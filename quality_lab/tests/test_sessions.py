import csv
import io
from contextlib import closing

from quality_lab import batches, beans, diagnostics, experiments, notify, reviews, store
from quality_lab.client import DecaidClient
from quality_lab.sync import perform_sync
from test_api_cli import SOURCE, _request, api
from test_insights import review_url
from test_lab import espresso
from test_prediction import label
from test_reviews import _edit, _post
from test_workspace import get


def sync(db, fake, stamps):
    fake.shots = {str(i): espresso(i, stamp='2026-01-02T' + t, batch=None) for i, t in enumerate(stamps)}
    perform_sync(db, DecaidClient(fake.url), SOURCE)


def sessions(base):
    return get(base, 'overview')['sessions']


def ids(base):
    return [group['ids'] for group in sessions(base)['groups']]


def command(base, **kwargs):
    return dict(source_instance=SOURCE, token=sessions(base)['token'], **kwargs)


def test_v5_with_feedback_upgrades_once(db_path, fake_decaid):
    with closing(store.connect(db_path)) as db:
        db.executescript(store.SCHEMA_SQL + reviews.SCHEMA_SQL + diagnostics.SCHEMA_SQL + beans.SCHEMA_SQL
                         + batches.SCHEMA_SQL + experiments.SCHEMA_SQL + notify.SCHEMA_SQL)
        db.execute('PRAGMA user_version=5')
        sync(db, fake_decaid, ['00:00Z', '00:05Z'])
        label(db, 0, 0, repeat=False, note='原记录')
        before = reviews.events(db, SOURCE, '0')
    with closing(store.connect(db_path)) as db:
        store.init_db(db)
        store.init_db(db)
        assert db.execute('PRAGMA user_version').fetchone()[0] == store.SCHEMA_VERSION
        assert reviews.events(db, SOURCE, '0') == before
        assert store.review_detail(db, SOURCE, '1', False)['session']['previous']['source_shot_id'] == '0'
        assert not db.execute('PRAGMA foreign_key_check').fetchall()


def test_boundaries_gap_utc_persistence_conflicts_and_revisions(api, db, db_path, fake_decaid):
    base, _ = api
    url = base + '/api/v1/sessions'
    sync(db, fake_decaid, ['00:00Z', '08:30+08:00', '01:01Z', '01:06Z', '01:10Z', '01:12', '01:18Z', '01:18Z', '01:19Z'])
    fake_decaid.shots['3']['workflow']['context']['targetYield'] = 42
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    perform_sync(db, DecaidClient(fake_decaid.url), 'other')
    assert sessions(base)['gap_minutes'] == 30 and sessions(base)['ambiguous'] == 3
    assert ids(base) == [['8'], ['4'], ['3'], ['2'], ['0', '1']]
    split = command(base, action='split', before='0', after='1')
    assert _post(url, split, Origin='https://other.invalid')[0] == 403
    assert _post(url, dict(split, source_instance='other'))[0] == 400
    assert _post(url, dict(split, after='2'))[0] == 409
    assert _post(url, dict(split, after='6'))[0] == 409
    assert _post(url, split)[0] == 200
    assert _post(url, split)[0] == 409
    with closing(store.connect(db_path)) as reopened:
        store.init_db(reopened)
        assert store.review_detail(reopened, 'other', '1', False)['session']['previous']
        assert store.review_detail(reopened, SOURCE, '1', False)['session']['previous'] is None
    assert _post(url, command(base, action='gap', minutes=True))[0] == 400
    assert _post(url, command(base, action='gap', minutes=45))[0] == 200
    assert ids(base)[-2:] == [['1', '2'], ['0']]
    assert _post(url, command(base, action='auto', before='0', after='1'))[0] == 200
    assert _post(url, command(base, action='merge', before='2', after='3'))[0] == 200
    assert ids(base)[-1] == ['0', '1', '2', '3']
    stale = command(base, action='split', before='2', after='3')
    fake_decaid.shots['2']['annotations']['espressoNotes'] = 'changed'
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert _post(url, stale)[0] == 409
    assert ids(base)[-1] == ['0', '1', '2']
    assert all(req['method'] == 'GET' for req in fake_decaid.requests)


def test_session_bean_proposals_are_guarded_and_never_write_a_review(api, db, fake_decaid):
    base, _ = api
    sync(db, fake_decaid, ['00:00Z', '00:04Z', '00:08Z'])
    bean = dict(batch='lot', name='豆', roast_date='2026-01-01', dose=18, grinder='K6', grind_setting='45')
    beans.save(db, SOURCE, dict(source_instance=SOURCE, expected_version=0, batch=bean, active=None))
    url = base + '/api/v1/sessions'
    body = command(base, action='setup', first='0', batch='lot')
    assert _post(url, dict(body, batch='missing'))[0] == 400
    assert _post(url, body)[0] == 200
    view = get(base, 'source-shots/1/review')
    proposal = view['session']['suggestion']
    assert proposal == {'coffee_batch': 'lot', 'dose_g': 18, 'grinder': 'K6', 'grind_setting': '45'}
    assert view['review'] is None and view['bean']['batch'] is None
    edit = dict(_edit(view, dict(proposal, state='accepted')), setup_token=view['session']['setup_token'])
    label(db, 0, 8, grinder='K6', grind_setting='44', coffee_batch='lot', dose_g=17)
    assert _post(review_url(base, '1'), edit)[0] == 409
    fresh = get(base, 'source-shots/1/review')['session']
    assert fresh['suggestion'] == dict(proposal, grind_setting='44', dose_g=17)
    assert _post(review_url(base, '1'), dict(edit, setup_token=fresh['setup_token']))[0] == 200
    assert get(base, 'source-shots/1/review')['session']['suggestion'] == {}
    assert _post(url, command(base, action='setup', first='0', batch=None))[0] == 200


def test_session_suggestions_follow_recorded_equipment_and_respect_other_coffees(api, db, fake_decaid):
    base, _ = api
    sync(db, fake_decaid, ['00:00Z', '00:04Z', '00:08Z'])
    fake_decaid.shots['0']['workflow']['context'].update(beanBatchId='A', grinderModel='ZP6', grinderSetting='4')
    fake_decaid.shots['1']['workflow']['context'].update(coffeeName='豆')
    fake_decaid.shots['2']['workflow']['context'].update(coffeeName='另一款')
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    bean = dict(batch='A', name='豆', dose=18, grinder='K6', grind_setting='45')
    beans.save(db, SOURCE, dict(source_instance=SOURCE, expected_version=0, batch=bean, active=None))
    assert _post(base + '/api/v1/sessions', command(base, action='setup', first='0', batch='A'))[0] == 200
    suggestion = get(base, 'source-shots/1/review')['session']['suggestion']
    assert suggestion == dict(coffee_batch='A', grinder='ZP6', grind_setting='4', dose_g=18)
    assert get(base, 'source-shots/2/review')['session']['suggestion'] == {}
    label(db, 0, None, grinder='C40')
    suggestion = get(base, 'source-shots/1/review')['session']['suggestion']
    assert suggestion == dict(coffee_batch='A', grinder='C40', dose_g=18)
    label(db, 0, None, grinder='C40', grind_setting='0')
    assert get(base, 'source-shots/1/review')['session']['suggestion']['grind_setting'] == '0'


def test_backfill_changes_the_previous_shot_without_retargeting_feedback(api, db, fake_decaid):
    base, _ = api
    sync(db, fake_decaid, ['00:00Z', '00:08Z'])
    view = get(base, 'source-shots/1/review')
    feedback = dict(state='accepted', preference='same', previous_shot_id='0',
                    previous_revision_id=view['session']['previous']['current_revision_id'])
    assert _post(review_url(base, '1'), _edit(view, feedback))[0] == 200
    fake_decaid.shots['2'] = espresso(2, stamp='2026-01-02T00:04Z', batch=None)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    changed = get(base, 'source-shots/1/review')
    assert changed['session']['previous']['source_shot_id'] == '2' and changed['session']['preference_stale']
    assert changed['review'] == feedback
    assert _post(review_url(base, '1'), _edit(changed, dict(feedback, preference='current')))[0] == 409


def test_categorical_taste_export_inbox_and_exact_previous_guard(api, db, fake_decaid):
    base, _ = api
    sync(db, fake_decaid, ['00:00Z', '00:04Z', '00:08Z'])
    label(db, 0, 0, repeat=False, note='保留')
    first = get(base, 'source-shots/0/review')
    url = review_url(base, '1')
    view = get(base, 'source-shots/1/review')
    feedback = dict(state='accepted', satisfaction='happy', palate=['sweet', 'rich'], next_action='finer',
                    preference='current', previous_shot_id='0', previous_revision_id=first['current_revision_id'])
    for change in [dict(satisfaction=4), dict(next_action='auto'), dict(preference=[]), dict(previous_revision_id=True)]:
        assert _post(url, _edit(view, dict(feedback, **change)))[0] == 400
    assert _post(url, _edit(view, dict(state='accepted', preference='same')))[0] == 400
    for change in [dict(state='excluded'), dict(issues=['sensor'])]:
        status, error = _post(url, _edit(view, dict(feedback, **change)))
        assert status == 400 and error['error']['code'] == 'invalid_review'
        assert 'preference' in error['error']['message']
    assert _post(url, _edit(view, dict(feedback, previous_shot_id='2')))[0] == 409
    assert _post(url, _edit(view, feedback))[0] == 200
    assert _post(url, _edit(view, feedback))[0] == 409
    row = next(r for r in get(base, 'overview')['items'] if r['source_shot_id'] == '1')
    assert row['satisfaction'] == 'happy' and row['rating'] is None and row['palate'] == ['sweet', 'rich']
    for path in ['history?quality=tasting', 'tastings']:
        assert [s['source_shot_id'] for s in get(base, path)['items']] == ['2']
    assert get(base, 'learning')['gaps']['unrated_eligible'] == 2
    csv_rows = csv.DictReader(io.StringIO(_request(base + '/api/v1/export?format=csv')[2].decode()))
    row = next(r for r in csv_rows if r['source_shot_id'] == '1')
    assert row['local_satisfaction'] == 'happy' and row['local_rating'] == '' and row['local_previous_shot_id'] == '0'
    assert _post(review_url(base, '0'), _edit(first, dict(first['review'], satisfaction='fair')))[0] == 200
    assert get(base, 'source-shots/0/review')['review'] == dict(first['review'], satisfaction='fair')
    assert _post(base + '/api/v1/sessions', command(base, action='split', before='0', after='1'))[0] == 200
    changed = get(base, 'source-shots/1/review')
    assert changed['session']['previous'] is None and changed['session']['preference_stale']
    assert _post(url, _edit(changed, dict(feedback, preference='previous')))[0] == 409
    assert _post(url, _edit(changed, dict(feedback, note='保留原比较')))[0] == 200
    assert get(base, 'source-shots/1/review')['history'][1]['review'] == feedback


def test_checkup_valid_per_metric_history_and_events_without_taste(api, db, fake_decaid):
    base, _ = api
    fake_decaid.shots = {str(i): espresso(i) for i in range(14)}
    for frame in fake_decaid.shots['0']['measurements']:
        frame['machine']['flow'] = 0.2
    for frame in fake_decaid.shots['12']['measurements'][25:42]:
        frame['machine']['flow'] = 0.2
    for frame in fake_decaid.shots['12']['measurements']:
        del frame['scale']
    fake_decaid.shots['13']['timestamp'] = '2026-01-18T00:00:00'
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)

    def check(i):
        return get(base, f'source-shots/{i}/review')['checkup']

    assert check(0)['resistance']['status'] == 'missing'
    assert check(7)['consistency']['status'] == 'collecting'
    assert check(8)['consistency']['status'] == 'observation'
    latest = check(12)
    assert latest['consistency']['status'] == 'ready' and latest['consistency']['samples'] == 12
    assert latest['resistance']['samples'] == 11 and latest['resistance']['status'] == 'observation'
    assert latest['data']['scale'] is False and latest['pressure']['value'] == 9
    assert latest['flow']['events'][0]['start'] == 5 and latest['temperature']['mae'] is None
    assert check(13)['consistency']['status'] == 'unknown_time'
    assert check(13)['consistency']['value'] == 20 and check(13)['resistance']['value'] is not None
