import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from threading import Event

import pytest

from quality_lab import beans, diagnostics, notify, overview, reviews, store
from quality_lab.client import DecaidClient
from quality_lab.sync import perform_sync
from test_api_cli import SOURCE, _json, api
from test_insights import review_url
from test_lab import espresso
from test_prediction import label
from test_reviews import _edit, _post


def get(base, path):
    code, _, data = _json(base + '/api/v1/' + path)
    assert code == 200, data
    return data


def test_history_reuses_idle_reader_and_concurrent_requests_see_independent_snapshots(api, db, fake_decaid, monkeypatch):
    base, _ = api
    fake_decaid.shots = {'1': espresso(1)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    history = reviews.history
    readers = []
    started, resume = Event(), Event()

    def read(connection, *args, **kwargs):
        readers.append(connection)
        page = history(connection, *args, **kwargs)
        if len(readers) == 2:
            started.set()
            assert resume.wait(5)
            assert history(connection, *args, **kwargs) == page
        return page

    monkeypatch.setattr(reviews, 'history', read)
    first = get(base, 'history')
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(get, base, 'history')
        try:
            assert started.wait(5)
            label(db, 1, 9)
            assert get(base, 'history')['reviewed'] == 1
        finally:
            resume.set()
        assert pending.result() == first
    assert readers[0] is readers[1] and readers[2] is not readers[1]
    assert get(base, 'history')['items'][0]['rating'] == 9


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows locks open database files')
def test_history_and_overview_reopen_replaced_database(api, db_path, fake_decaid):
    base, _ = api
    replacement = db_path.with_name('replacement.sqlite3')
    fake_decaid.shots = {'1': espresso(1)}
    with closing(store.connect(replacement)) as db:
        store.init_db(db)
        perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)

    paths = ('history', 'overview')
    assert [get(base, path)['items'] for path in paths] == [[], []]
    replacement.replace(db_path)
    assert [len(get(base, path)['items']) for path in paths] == [1, 1]
    with closing(store.connect(db_path)) as db:
        label(db, 1, 9)
    assert [get(base, path)['items'][0]['rating'] for path in paths] == [9, 9]


def test_overview_reuses_one_snapshot_until_commit_source_or_local_day_changes(api, db, fake_decaid, monkeypatch):
    base, server = api
    fake_decaid.shots = {'1': espresso(1)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    calls = []
    build = overview.overview
    now = datetime(2026, 1, 10, 15, 59, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return now.astimezone(tz)

    def counted(*args):
        calls.append(1)
        return build(*args)

    monkeypatch.setattr(overview, 'datetime', Clock)
    monkeypatch.setattr(overview, 'overview', counted)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: get(base, 'overview'), range(4)))
    assert len(calls) == 1 and all(data == results[0] for data in results)
    assert results[0]['today'] == '2026-01-10' and results[0]['items'][0]['rating'] is None
    label(db, 1, 9)
    assert get(base, 'overview')['items'][0]['rating'] == 9
    now += timedelta(minutes=1)
    assert get(base, 'overview')['today'] == '2026-01-11'
    server._target = (server.config.base_url, 'other')
    other = get(base, 'overview')
    assert other['items'] == [] and other['source_instance'] == 'other'
    assert len(calls) == 4


def test_overview_calendar_coverage_and_missing_data(api, db, fake_decaid):
    base, _ = api
    assert get(base, 'overview')['items'] == []
    shots = fake_decaid.shots = {str(i): espresso(i, stamp=stamp, batch=None) for i, stamp in enumerate([
        '2026-01-01T15:59:59Z', '2026-01-01T16:00:00Z', '2026-01-02T00:01:00',
        '2026-01-01T20:00:00+01:00', '2026-01-01T21:00:00Z', '2026-01-03T01:00:00Z'])}
    shots['1']['annotations']['actualDoseWeight'] = 18
    shots['3']['workflow']['profile']['title'] = 'Cleaning/Forward flush'
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    perform_sync(db, DecaidClient(fake_decaid.url), 'other')
    label(db, 0, 0, dose_g=17.5, yield_g=35)
    url = review_url(base, '4')
    _post(url, _edit(_json(url)[2], {'state': 'excluded'}))
    del shots['5']
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    report = get(base, 'overview')
    rows = {item['source_shot_id']: item for item in report['items']}
    assert set(rows) == set('01234') and report['timezone'] == 'Asia/Shanghai'
    assert rows['0']['day'] == '2026-01-01' and rows['1']['day'] == '2026-01-02'
    assert rows['2']['day'] is None and rows['3']['day'] == '2026-01-02'
    assert sum(item['eligible'] for item in rows.values()) == 3
    assert rows['0']['rating'] == 0 and rows['1']['rating'] is None
    assert rows['0']['dose_source'] == 'manual' and rows['0']['ratio'] == 2
    assert rows['1']['dose_source'] == 'target' and rows['2']['dose_g'] is None
    assert rows['0']['pressure'] == 9 and rows['0']['flow'] == 2
    assert rows['0']['batch'] is None and rows['0']['grinder'] is None
    assert _json(base + '/api/v1/overview', 'POST')[0] == 405


def test_groups_split_on_recipe_grinder_time_and_unknown_dates(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): espresso(i, batch=None) for i in range(9)}
    shots['2']['workflow']['context']['grinderModel'] = 'B'
    shots['3']['workflow']['profile']['steps'][0]['pressure'] = 8
    shots['4']['timestamp'] = '2026-01-14T12:00:00'
    shots['5']['timestamp'] = '2026-03-01T01:00:00Z'
    shots['6']['timestamp'] = '2026-03-01T02:00:00Z'
    shots['7']['workflow']['context']['beanBatchId'] = 'known'
    shots['8']['workflow']['context']['targetYield'] = 45
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    groups = get(base, 'overview')['groups']
    assert {frozenset(g['ids']) for g in groups} == {frozenset('01'), frozenset('56')}
    assert all(g['uncertain'] for g in groups)


def test_groups_keep_nearby_shots_across_other_grinders(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): espresso(i, batch=None) for i in range(4)}
    for i, shot in enumerate(shots.values()):
        shot['workflow']['context']['grinderModel'] = 'AB'[i % 2]
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert [group['ids'] for group in get(base, 'overview')['groups']] == [['3', '1'], ['2', '0']]


def batch_request(base, changes):
    rows = get(base, 'overview')['items']
    return {'source_instance': SOURCE, 'changes': changes,
            'shots': [{key: row[key] for key in ('source_shot_id', 'current_revision_id', 'version')} for row in rows]}


def test_batch_preview_preserves_pending_review_conflicts_and_undo(api, fake_decaid, db):
    base, _ = api
    url = base + '/api/v1/batches'
    fake_decaid.shots = {str(i): espresso(i, batch=None) for i in range(4)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    label(db, 0, 0, note='original', repeat=False)
    label(db, 2, 7, grinder='manual')
    body = batch_request(base, {'coffee_batch': 'spring', 'grinder': 'K6'})
    assert _post(url + '/preview', body, Origin='https://other.invalid')[0] == 403
    assert _post(url + '/preview', dict(body, changes={'rating': 9}))[0] == 400
    assert _post(url + '/preview', dict(body, shots=body['shots'] * 2))[0] == 400
    assert _post(url + '/preview', dict(body, source_instance='other'))[0] == 400
    code, preview = _post(url + '/preview', body)
    assert code == 200 and preview['count'] == 3 and preview['skipped'][0]['reason'] == 'filled'
    assert reviews.current(db, SOURCE, '1')['version'] == 0
    action = dict(body, token=preview['token'])
    assert _post(url, dict(action, changes={'grinder': 'other'}))[0] == 409
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: _post(url, action), range(2)))
    assert results[0] == results[1] and results[0][0] == 200
    pending = get(base, 'source-shots/1/review')
    assert pending['state'] == 'pending' and pending['version'] == 1 and pending['bean']['batch'] == 'spring'
    assert get(base, 'history')['reviewed'] == 2
    assert get(base, 'source-shots/0/review')['review'] == dict(state='accepted', rating=0, note='original',
                                                              repeat=False, coffee_batch='spring', grinder='K6')
    assert reviews.current(db, SOURCE, '2')['version'] == 1
    undo = {'source_instance': SOURCE, 'token': preview['token']}
    assert _post(url + '/undo', undo)[0] == _post(url + '/undo', undo)[0] == 200
    assert _post(url, action)[1]['undone']
    assert reviews.current(db, SOURCE, '1')['review'] is None
    assert reviews.current(db, SOURCE, '1')['version'] == 2
    assert reviews.current(db, SOURCE, '0')['review']['note'] == 'original'
    assert len(get(base, 'batches')['items']) == 1
    assert _post(review_url(base, '1'), _edit(get(base, 'source-shots/1/review'), {'state': 'pending', 'rating': 5}))[0] == 400


def test_batch_sync_and_post_edit_prevent_partial_writes(api, fake_decaid, db):
    base, _ = api
    url = base + '/api/v1/batches'
    shots = fake_decaid.shots = {str(i): espresso(i) for i in range(3)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    body = batch_request(base, {'state': 'excluded'})
    preview = _post(url + '/preview', body)[1]
    shots['0']['annotations']['actualYield'] = 38
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert _post(url, dict(body, token=preview['token']))[0] == 409
    assert get(base, 'history')['reviewed'] == 0
    body = batch_request(base, {'state': 'excluded'})
    preview = _post(url + '/preview', body)[1]
    assert _post(url, dict(body, token=preview['token']))[0] == 200
    assert get(base, 'history?state=excluded')['total'] == 3
    label(db, 0, 8, note='subsequent')
    assert _post(url + '/undo', {'source_instance': SOURCE, 'token': preview['token']})[0] == 409
    assert get(base, 'history?state=excluded')['total'] == 2
    assert reviews.current(db, SOURCE, '0')['review']['note'] == 'subsequent'


def test_upgrade_from_v3_with_beans_reviews_and_revisions(db_path, fake_decaid):
    with closing(store.connect(db_path)) as db:
        db.executescript(store.SCHEMA_SQL + reviews.SCHEMA_SQL + diagnostics.SCHEMA_SQL + beans.SCHEMA_SQL
                         + notify.SCHEMA_SQL)
        fake_decaid.shots = {'1': espresso(1)}
        perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
        label(db, 1, 0, golden=True)
        beans.save(db, SOURCE, {'source_instance': SOURCE, 'expected_version': 0, 'active': 'lot',
                                'batch': {'batch': 'lot', 'name': '原豆'}})
        original = reviews.events(db, SOURCE, '1')
        db.execute('DROP TABLE notification_outbox')
        db.execute('DROP TABLE notification_baseline')
        db.execute('PRAGMA user_version=3')
        store.init_db(db)
        store.init_db(db)
        assert db.execute('pragma user_version').fetchone()[0] == store.SCHEMA_VERSION
        assert reviews.events(db, SOURCE, '1') == original
        assert beans.book(db, SOURCE)['active'] == 'lot'
        assert db.execute('select count(*) from annotation_batches').fetchone()[0] == 0
        assert db.execute('select count(*) from experiments').fetchone()[0] == 0
        assert notify.has_baseline(db, SOURCE)
        assert db.execute('select count(*) from notification_outbox').fetchone()[0] == 0
        assert db.execute('pragma integrity_check').fetchone()[0] == 'ok'
        assert not db.execute('pragma foreign_key_check').fetchall()


def trial_shot(i, minutes=0, dial='3.5', lot='lot'):
    stamp = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    shot = espresso(i, stamp=stamp.isoformat(), batch=lot)
    shot['workflow']['context'].update(grinderModel='K6', grinderSetting=dial)
    shot['workflow']['profile']['steps'][0]['temperature'] = 93
    return shot


def start_trial(base, parameter='grind', target='3.4'):
    baseline = get(base, 'overview')['items'][0]
    return {'action': 'start', 'source_instance': SOURCE, 'id': 'trial-1', 'parameter': parameter,
            'target': target, 'before': {k: baseline[k] for k in ('source_shot_id', 'current_revision_id', 'version')}}


def decision(trial, action, **fields):
    return {'source_instance': SOURCE, 'id': trial['id'], 'action': action, 'version': trial['version'], **fields}


def test_trial_ignores_backfill_freezes_pair_and_flags_later_edits(api, db, fake_decaid):
    base, _ = api
    url = base + '/api/v1/experiments'
    shots = fake_decaid.shots = {'1': trial_shot(1, -10)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    body = start_trial(base)
    assert _post(url, dict(body, target='3,50'))[0] == 400
    assert _post(url, dict(body, source_instance='other'))[0] == 400
    status, trial = _post(url, body)
    assert status == 200 and _post(url, body)[1] == trial
    assert _post(url, dict(body, id='other'))[0] == 409
    shots.update({'2': trial_shot(2, -1, '3.4'), '3': trial_shot(3, 1, '3,40')})
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    active = get(base, 'experiments')['items'][0]
    assert active['before_start_count'] == 1
    assert [item['source_shot_id'] for item in active['candidates']] == ['3']
    candidate = active['candidates'][0]
    assert not candidate['warnings'] and candidate['matched']
    accept = decision(trial, 'pair', token=candidate['token'])
    code, paired = _post(url, accept)
    assert code == 200 and paired['status'] == 'paired' and paired['after']['rating'] is None
    assert _post(url, accept)[1] == paired
    assert _post(url, decision(trial, 'cancel'))[0] == 409
    feedback = decision(paired, 'feedback', result='better', note='甜感更好')
    assert _post(url, feedback)[1]['status'] == 'complete'
    assert _post(url, feedback)[1]['result'] == 'better'
    shots['4'] = trial_shot(4, 2, '3.4')
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    label(db, 3, 0)
    historical = get(base, 'experiments')['items'][0]
    assert historical['after']['source_shot_id'] == '3' and historical['after']['rating'] is None
    assert historical['changed'] == ['after'] and historical['note'] == '甜感更好'
    del shots['1']
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert 'before' in get(base, 'experiments')['items'][0]['deleted']


def test_trial_uses_annotated_doses_for_current_setting_and_both_snapshots(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {'1': trial_shot(1, -5)}
    shots['1']['annotations']['actualDoseWeight'] = 17.5
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    current = _json(review_url(base, '1'))[2]['advice']['current']
    assert (current['dose'], current['dose_source']) == (17.5, 'annotation')
    url = base + '/api/v1/experiments'
    assert _post(url, start_trial(base, 'dose', 17.5))[0] == 400
    trial = _post(url, start_trial(base, 'dose', 18.5))[1]
    assert trial['before']['dose'] == 17.5 and trial['before']['dose_basis'] == 'annotation'
    shots['2'] = trial_shot(2, 1)
    shots['2']['annotations']['actualDoseWeight'] = 18.5
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    candidate = get(base, 'experiments')['items'][0]['candidates'][0]
    assert candidate['matched'] and candidate['dose'] == 18.5
    paired = _post(url, decision(trial, 'pair', token=candidate['token']))[1]
    assert paired['after']['dose'] == 18.5 and paired['after']['dose_basis'] == 'annotation'


def test_trial_annotation_equal_to_original_target_does_not_hide_new_dose(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {'1': trial_shot(1, -5)}
    shots['1']['annotations']['actualDoseWeight'] = 18
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    url = base + '/api/v1/experiments'
    trial = _post(url, start_trial(base, 'dose', 18.5))[1]
    assert trial['before']['dose_source'] == 'target'
    shots['2'] = trial_shot(2, 1)
    shots['2']['annotations']['actualDoseWeight'] = 18.5
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    candidate = get(base, 'experiments')['items'][0]['candidates'][0]
    assert candidate['dose'] == 18.5 and candidate['matched']


def test_experiment_flags_annotated_dose_change_and_invalid_targets(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {'1': trial_shot(1, -5)}
    shots['1']['annotations']['actualDoseWeight'] = 17.5
    shots['1']['workflow']['context']['targetYield'] = 0
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    url = base + '/api/v1/experiments'
    trial = _post(url, start_trial(base))[1]
    shots['2'] = trial_shot(2, 1, '3.4')
    shots['2']['annotations']['actualDoseWeight'] = 20
    shots['2']['workflow']['context']['targetYield'] = 0
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    candidate = get(base, 'experiments')['items'][0]['candidates'][0]
    assert not candidate['matched']
    assert 'dose' in candidate['warnings'] and 'missing_target_yield' in candidate['warnings']
    assert candidate['target_yield'] is None and candidate['dose_g'] == 20
    assert _post(url, decision(trial, 'pair', token=candidate['token']))[0] == 409


def test_trial_allows_rating_but_blocks_setup_changes_and_exclusion(api, db, fake_decaid):
    base, _ = api
    url = base + '/api/v1/experiments'
    shots = fake_decaid.shots = {'1': trial_shot(1, -5)}
    shots['1']['annotations']['actualDoseWeight'] = 17
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    label(db, 1, None, dose_g=18)
    trial = _post(url, start_trial(base))[1]
    assert trial['before']['dose'] == 18 and trial['before']['dose_basis'] == 'manual'
    shots['2'] = trial_shot(2, 1, '3.4')
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    label(db, 2, 7, dose_g=18)
    label(db, 1, 5, dose_g=18)
    active = get(base, 'experiments')['items'][0]
    assert active['changed'] == ['before'] and not active['baseline_blocked']
    assert active['before']['rating'] is None and active['candidates'][0]['matched']
    pair = decision(trial, 'pair', token=active['candidates'][0]['token'])
    label(db, 1, 5, dose_g=17)
    assert get(base, 'experiments')['items'][0]['baseline_blocked']
    assert _post(url, pair)[0] == 409
    label(db, 1, 5, dose_g=18, issues=['sensor'])
    assert _post(url, pair)[0] == 409
    label(db, 1, 5, dose_g=18)
    assert _post(url, pair)[0] == 200


def test_trial_guards_changed_candidates_and_confounders(api, db, fake_decaid):
    base, _ = api
    url = base + '/api/v1/experiments'
    shots = fake_decaid.shots = {'1': trial_shot(1, -5)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    trial = _post(url, start_trial(base))[1]
    shots.update({'2': trial_shot(2, 1, '3.4', 'other'), '3': trial_shot(3, 2, '3.4')})
    shots['3']['workflow']['context']['targetDoseWeight'] = 20
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    candidates = get(base, 'experiments')['items'][0]['candidates']
    assert not candidates[0]['matched'] and 'batch' in candidates[0]['warnings']
    assert 'dose' in candidates[1]['warnings'] and 'intervening' in candidates[1]['warnings']
    assert _post(url, decision(trial, 'pair', token=candidates[1]['token']))[0] == 409
    skipped = _post(url, decision(trial, 'skip', token=candidates[0]['token']))[1]
    assert skipped['version'] == 2
    candidate = get(base, 'experiments')['items'][0]['candidates'][0]
    assert 'dose' in candidate['warnings'] and not candidate['matched']
    label(db, 3, 8)
    assert _post(url, decision(skipped, 'pair', token=candidate['token']))[0] == 409
    assert _post(url, decision(skipped, 'cancel'))[1]['status'] == 'cancelled'


def test_temperature_change_preserves_step_shape_and_missing_controls(api, db, fake_decaid):
    base, _ = api
    url = base + '/api/v1/experiments'
    shots = fake_decaid.shots = {'1': trial_shot(1, -5, lot=None)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    trial = _post(url, start_trial(base, 'temperature', 94))[1]
    shots['2'] = trial_shot(2, 1, lot=None)
    shots['2']['workflow']['profile']['steps'][0]['temperature'] = 94
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    candidate = get(base, 'experiments')['items'][0]['candidates'][0]
    assert candidate['warnings'] == ['missing_batch'] and not candidate['matched']
    assert _post(url, decision(trial, 'pair', token=candidate['token']))[0] == 409
    assert _post(url, decision(trial, 'pair', token=candidate['token'], acknowledge=True))[1]['status'] == 'paired'


def test_golden_priority_only_in_same_recipe_and_lot(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {str(i): trial_shot(i, i - 10) for i in range(4)}
    shots['2']['workflow']['context']['beanBatchId'] = 'other'
    shots['3']['workflow']['context']['targetYield'] = 50
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    label(db, 0, 9, golden=True)
    rows = {r['source_shot_id']: r for r in get(base, 'overview')['items']}
    assert rows['1']['similarity'] == 100 and rows['1']['rating'] is None
    assert not rows['2'].get('similarity') and not rows['3'].get('similarity')


def test_auto_linked_dial_needs_confirmation(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {'1': trial_shot(1, -5)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    beans.save(db, SOURCE, {'source_instance': SOURCE, 'expected_version': 0, 'active': 'lot',
                            'batch': {'batch': 'lot', 'name': '原豆', 'grinder': 'K6', 'grind_setting': '3.4'}})
    url = base + '/api/v1/experiments'
    trial = _post(url, start_trial(base))[1]
    shots['2'] = trial_shot(2, 1, lot=None)
    context = shots['2']['workflow']['context']
    context.pop('grinderSetting')
    context.pop('coffeeName', None)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    candidate = get(base, 'experiments')['items'][0]['candidates'][0]
    assert 'inferred_grind' in candidate['warnings']
    assert _post(url, decision(trial, 'pair', token=candidate['token']))[0] == 409


def test_local_date_history_filter_and_roast_age_match_overview(api, db, fake_decaid):
    base, _ = api
    shots = fake_decaid.shots = {'1': espresso(1, stamp='2026-01-01T16:05:00Z'),
                                '2': espresso(2, stamp='2026-01-02T03:03:00')}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    beans.save(db, SOURCE, {'source_instance': SOURCE, 'expected_version': 0, 'active': 'lot',
                            'batch': {'batch': 'lot', 'name': '原豆', 'roast_date': '2026-01-01'}})
    assert _json(base + '/health')[2]['timezone'] == 'Asia/Shanghai'
    assert get(base, 'history?since=2026-01-02&local_dates=true')['items'][0]['source_shot_id'] == '1'
    assert get(base, 'history?since=2026-01-02')['items'][0]['source_shot_id'] == '2'
    assert get(base, 'source-shots/1/review')['bean']['age'] == 1
    assert get(base, 'source-shots/2/review')['bean']['age'] is None
    assert {r['source_shot_id']: r['age'] for r in get(base, 'beans')['batches'][0]['items']} == {'1': 1, '2': None}
    assert get(base, 'history?since=2026-01-02&local_dates=true')['total'] == 1


def test_trial_records_suggested_target_and_distinguishes_custom_change(api, db, fake_decaid):
    base, _ = api
    fake_decaid.shots = {'1': trial_shot(1, -5)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    url = base + '/api/v1/experiments'
    body = dict(start_trial(base), suggestion={'parameter': 'grind', 'target': '3,40'})
    trial = _post(url, body)[1]
    assert trial['followed_suggestion'] is True
    assert _post(url, decision(trial, 'cancel'))[0] == 200
    different = _post(url, dict(body, id='second', target='3.3'))[1]
    assert different['followed_suggestion'] is False and different['suggestion'] == body['suggestion']
