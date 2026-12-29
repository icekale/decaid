import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from threading import Event

import pytest

from quality_lab import batches, beans, coach, diagnostics, evidence, experiments, llm, notify, reviews, sessions, store
from quality_lab.canonical import sha256_hex
from quality_lab.client import DecaidClient
from quality_lab.config import ConfigError, load_config
from quality_lab.server import QualityLabHTTPServer
from quality_lab.sync import perform_sync
from quality_lab.time_utils import utc_now, utc_now_iso
from test_api_cli import SOURCE, _json, api
from test_lab import espresso
from test_prediction import label
from test_reviews import _post
from test_sessions import sync

KEY = 'secret-provider-fixture'
SETTINGS = dict(source_instance=SOURCE, enabled=True, model='test/model', daily_limit=30, automatic=False, version=0,
                provider_hash=sha256_hex('https://fixture.invalid/v1'))
PART = dict(text='总时长为{duration}。', refs=['duration'])
REPORT = dict(observation=PART, hypothesis=PART, suggestion=PART, tasting=PART)


def result(content):
    message = dict(role='assistant', content=json.dumps(content, ensure_ascii=False))
    return dict(choices=[dict(message=message)], usage=dict(total_tokens=42))


def tool(name, args='{}'):
    call = dict(id='call_a', type='function', function=dict(name=name, arguments=args))
    return dict(choices=[dict(message=dict(role='assistant', tool_calls=[call]))])


def identity(db, key='1'):
    row = store.get_shot_row(db, SOURCE, key)
    return dict(source_instance=SOURCE, source_shot_id=key, current_revision_id=row['current_revision_id'], ai_version=1,
                version=reviews.current(db, SOURCE, key)['version'])


@pytest.fixture
def cloud(api, monkeypatch):
    base, server = api
    server.config = replace(server.config, ai_api_key=KEY, ai_base_url='https://fixture.invalid/v1')
    calls = []

    def send(config, payload, timeout):
        calls.append(payload)
        return result({'ok': True}) if len(payload['messages']) == 1 else result(REPORT)

    monkeypatch.setattr(llm, 'send', send)
    return base + '/api/v1/ai/', calls, server


def test_v6_migration_keeps_saved_history_and_starts_off(db_path, fake_decaid):
    with closing(store.connect(db_path)) as db:
        db.executescript(store.SCHEMA_SQL + reviews.SCHEMA_SQL + diagnostics.SCHEMA_SQL + beans.SCHEMA_SQL
                         + batches.SCHEMA_SQL + experiments.SCHEMA_SQL + notify.SCHEMA_SQL + sessions.SCHEMA_SQL)
        db.execute('PRAGMA user_version=6')
        sync(db, fake_decaid, ['00:00Z', '00:08Z'])
        label(db, 1, 9, note='private')
        before = reviews.events(db, SOURCE, '1')
    with closing(store.connect(db_path)) as db:
        store.init_db(db)
        store.init_db(db)
        assert db.execute('PRAGMA user_version').fetchone()[0] == 7
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        assert reviews.events(db, SOURCE, '1') == before
        assert not llm.settings(db, load_config({}), SOURCE)['enabled']
        assert not db.execute('SELECT * FROM ai_jobs').fetchall()


@pytest.mark.parametrize('bad', ['http://example.org', 'https://user:private@example.org/v1',
                                 'https://example.org/hello?key=test', 'https://example.org:123456'])
def test_operator_only_configuration(bad):
    with pytest.raises(ConfigError):
        load_config({'QUALITY_LAB_AI_BASE_URL': bad})
    with pytest.raises(ConfigError):
        load_config({'QUALITY_LAB_AI_API_KEY': 'header\nvalue'})
    assert KEY not in repr(load_config({'QUALITY_LAB_AI_API_KEY': KEY}))


def test_disabled_consent_settings_and_connection(cloud, db):
    url, calls, server = cloud
    settings = _json(url + 'settings')[2]
    assert not settings['enabled'] and settings['configured'] and settings['provider'] == 'fixture.invalid'
    assert _post(url + 'test', {})[0] == 409
    assert _post(url + 'settings', SETTINGS, Origin='https://elsewhere.invalid')[0] == 403
    for changes in [dict(api_key=KEY), dict(source_instance='elsewhere'), dict(daily_limit=True),
                    dict(automatic='false'), dict(model=' x '), dict(model=KEY), dict(daily_limit=0)]:
        assert _post(url + 'settings', dict(SETTINGS, **changes))[0] == 400
    assert not calls
    assert _post(url + 'settings', SETTINGS)[0] == 200
    assert _post(url + 'settings', SETTINGS)[0] == 409
    assert _post(url + 'test', dict(source_instance=SOURCE, ai_version=1))[0] == 200
    assert len(calls) == 1 and SOURCE not in str(calls)
    settings = _json(url + 'settings')[2]
    assert (settings['calls'], settings['tokens']) == (1, 42)
    assert KEY not in str(settings) and KEY not in '\n'.join(db.iterdump())
    server.config = replace(server.config, ai_base_url='https://other.invalid/v1')
    assert not _json(url + 'settings')[2]['enabled']
    server.config = replace(server.config, ai_api_key=None)
    assert not _json(url + 'settings')[2]['configured']
    assert _post(url + 'settings', dict(SETTINGS, version=1))[0] == 409


def test_consent_requires_the_endpoint_seen_when_opening_settings(cloud):
    url, calls, server = cloud
    old = _json(url + 'settings')[2]
    server.config = replace(server.config, ai_base_url='https://fixture.invalid/other/v1')
    assert _post(url + 'settings', SETTINGS)[0] == 409
    current = _json(url + 'settings')[2]
    assert current['version'] == old['version'] and not current['enabled']
    assert current['provider_hash'] != old['provider_hash']
    assert _post(url + 'settings', dict(SETTINGS, provider_hash=current['provider_hash']))[0] == 200
    assert not calls


def test_report_cache_private_data_and_freshness(cloud, db, fake_decaid):
    url, calls, _ = cloud
    fake_decaid.shots = {'private/id': espresso('1', batch='private-batch', stamp='2026-01-01T00:00Z')}
    shot = fake_decaid.shots['private/id']
    shot['id'] = 'private/id'
    shot['annotations']['espressoNotes'] = 'private-note'
    shot['workflow']['profile']['title'] = 'private-recipe'
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    target = identity(db, 'private/id')
    assert _post(url + 'report', target)[0] == 409 and not calls
    _post(url + 'settings', SETTINGS)
    assert _post(url + 'cached', target)[1]['report'] is None and not calls
    status, reply = _post(url + 'report', target)
    assert status == 200 and not reply['cached']
    assert '20 s' in reply['report']['observation']['text']
    assert reply['report']['observation']['evidence'][0]['source'] == 'report'
    assert _post(url + 'report', target)[1]['cached']
    assert _post(url + 'cached', target)[1]['report'] == reply['report']
    assert len(calls) == 1
    for field in ('private', SOURCE, 'measurements', 'canonical_json', '2026-01', KEY):
        assert field not in str(calls)
    label(db, 'private/id', 8, note='private-label')
    assert _post(url + 'report', target)[0] == 409
    changed = identity(db, 'private/id')
    assert _post(url + 'cached', changed)[1]['report'] is None
    assert _post(url + 'report', changed)[0] == 200
    assert len(calls) == 2 and 'private' not in str(calls)
    _post(url + 'settings', dict(SETTINGS, model='other', version=1))
    assert _post(url + 'report', changed)[0] == 409 and len(calls) == 2
    changed['ai_version'] = 2
    assert _post(url + 'cached', changed)[1]['report'] is None
    shot['annotations']['espressoNotes'] = 'revised'
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert _post(url + 'report', changed)[0] == 409


def test_report_links_previous_and_limits_setup_to_recorded_numbers(cloud, db, fake_decaid, monkeypatch):
    url, calls, _ = cloud
    sync(db, fake_decaid, ['00:00Z', '00:08Z'])
    previous, current = fake_decaid.shots.values()
    previous['workflow']['context']['grinderSetting'] = 'private-grind'
    current['workflow']['context']['grinderSetting'] = '4.7'
    current['annotations']['actualDoseWeight'] = 18
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    _post(url + 'settings', SETTINGS)

    def respond(config, payload, timeout):
        calls.append(json.loads(payload['messages'][1]['content'])['facts'])
        return result(dict(REPORT, observation=dict(text='上一杯时长{previous_duration}。', refs=['previous_duration'])))

    monkeypatch.setattr(llm, 'send', respond)
    status, reply = _post(url + 'report', identity(db))
    assert status == 200
    assert reply['report']['observation']['evidence'][0]['id'] == '0'
    facts = calls[0]
    assert facts['grind'] == '研磨刻度 · 4.7' and 'previous_grind' not in facts
    assert facts['target_yield'] == '目标液重 · 36 g'
    assert facts['ratio'] == '按目标粉量估算的粉液比 · 1:2.011'
    assert '积累' in facts['diagnosis'] and '样本' in facts['prediction']
    label(db, 0, 7)
    assert _post(url + 'cached', identity(db))[1]['report'] is None
    view = store.review_detail(db, SOURCE, '1', False)
    view['report']['trend']['points'][-1]['inferred_grind'] = True
    assert 'grind' not in evidence.shot_facts(view)


def test_ineligible_and_stale_in_flight(cloud, db, fake_decaid, monkeypatch):
    url, calls, _ = cloud
    fake_decaid.shots = {'0': espresso(0), '1': espresso(1)}
    fake_decaid.shots['0']['workflow']['profile']['title'] = 'Cleaning/Forward flush'
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    _post(url + 'settings', SETTINGS)
    assert _post(url + 'report', identity(db, '0'))[0] == 409 and not calls

    def change(config, payload, timeout):
        with closing(store.connect(config.db_path)) as other:
            label(other, 1, 8)
        return result(REPORT)

    monkeypatch.setattr(llm, 'send', change)
    assert _post(url + 'report', identity(db))[0] == 409
    assert _post(url + 'cached', identity(db))[1]['report'] is None


@pytest.mark.parametrize('text', ['流速十分稳定，可继续观察。', '十分明显的偏差，建议核对粉量。'])
def test_chinese_adverb_is_not_a_rating(text):
    grounded = coach._ground(dict(text=text, refs=['flow']), {'flow': evidence.measurement('flow', 2)})
    assert grounded['text'] == text


@pytest.mark.parametrize('text', ['三十分钟', '十分之一', '十分钟后', '萃取三十秒', '评分八分', '评分十分。'])
def test_reject_literal_chinese_readings(text):
    with pytest.raises(llm.Error, match='模型回复'):
        coach._ground(dict(text=text, refs=['duration']), {'duration': evidence.measurement('duration', 20)})


@pytest.mark.parametrize('bad', [dict(text='速度过快', refs=['invented']), dict(text='{rating}', refs=['duration']),
                                 dict(text='萃取 999 秒', refs=['duration']), dict(text='ok', refs=[]),
                                 dict(text='ok', refs=[{}]), dict(text='时长{missing}', refs=['duration'])])
def test_reject_ungrounded_reports(cloud, db, fake_decaid, monkeypatch, bad):
    url, _, _ = cloud
    sync(db, fake_decaid, ['00:00Z', '00:08Z'])
    _post(url + 'settings', SETTINGS)
    monkeypatch.setattr(llm, 'send', lambda *_: result(dict(REPORT, observation=bad)))
    assert _post(url + 'report', identity(db))[0] == 502
    assert _post(url + 'cached', identity(db))[1]['report'] is None


def test_atomic_quota_and_failure_redaction(cloud, monkeypatch, caplog):
    url, _, _ = cloud
    _post(url + 'settings', dict(SETTINGS, daily_limit=1))

    def fail(*args):
        raise TimeoutError(KEY)

    monkeypatch.setattr(llm, 'send', fail)
    with ThreadPoolExecutor(3) as pool:
        replies = list(pool.map(lambda _: _post(url + 'test', dict(source_instance=SOURCE, ai_version=1)), range(3)))
    assert sorted(status for status, body in replies) == [429, 429, 502]
    assert _json(url + 'settings')[2]['calls'] == 1
    assert KEY not in str(replies) + caplog.text
    monkeypatch.setattr(llm, 'utc_now_iso', lambda: utc_now_iso(utc_now() + timedelta(days=1)))
    assert _json(url + 'settings')[2]['calls'] == 0


def test_tool_followup_and_limits(cloud, db, fake_decaid, monkeypatch):
    url, calls, _ = cloud
    sync(db, fake_decaid, ['00:00Z', '00:08Z'])
    label(db, 0, 8, note='private-note')
    _post(url + 'settings', SETTINGS)
    body = dict(identity(db), question='和上一杯相比？', history=[dict(question='怎样调整', answer='先核对粉量')])
    responses = iter([tool('compare_previous'), result(dict(text='上一杯时长{previous_duration}', refs=['previous_duration']))])

    def respond(config, payload, timeout):
        calls.append(json.dumps(payload, ensure_ascii=False))
        return next(responses)

    monkeypatch.setattr(llm, 'send', respond)
    status, reply = _post(url + 'chat', body)
    assert status == 200 and reply['answer']['evidence'][0]['id'] == '0'
    assert reply['tools'] == ['compare_previous'] and len(calls) == 2
    assert '怎样调整' in calls[0] and 'previous_duration' in calls[1] and 'private-note' not in str(calls)
    assert _json(url + 'settings')[2]['calls'] == 2
    assert _post(url + 'chat', dict(body, history=body['history'] * 5))[0] == 400
    assert _post(url + 'chat', dict(body, question=' '))[0] == 400
    for rejected in [tool('save_review'), tool('compare_previous', '{"sql":"x"}'), tool('get_drift'),
                     result(PART | {'refs': ['previous_duration']})]:
        monkeypatch.setattr(llm, 'send', lambda *_: rejected)
        assert _post(url + 'chat', body)[0] == 502
    assert len(reviews.events(db, SOURCE, '1')) == 0
    assert '怎样调整' not in '\n'.join(db.iterdump())


def test_report_and_chat_tool_reads_cannot_write(cloud, db, fake_decaid, monkeypatch):
    url, _, server = cloud
    sync(db, fake_decaid, ['00:00Z', '00:08Z'])
    _post(url + 'settings', SETTINGS)
    body = identity(db)
    query = evidence.query
    checked = []

    def check_read_only(connection, view, name):
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            connection.execute('UPDATE ai_usage SET calls=0')
        checked.append(name)
        return query(connection, view, name)

    monkeypatch.setattr(evidence, 'query', check_read_only)
    coach.report(db, server.config, SOURCE, body)
    responses = iter([tool('get_baseline'), result(PART)])
    monkeypatch.setattr(llm, 'send', lambda *_: next(responses))
    coach.chat(db, server.config, SOURCE, dict(body, question='我的基线呢？', history=[]))
    assert checked == ['compare_previous', 'compare_previous', 'get_baseline', 'get_baseline']
    assert llm.settings(db, server.config, SOURCE)['calls'] == 3
    assert not db.execute('PRAGMA query_only').fetchone()[0]
    with pytest.raises(llm.Error):
        coach.report(db, server.config, SOURCE, dict(body, version=-1), cached_only=True)
    assert not db.execute('PRAGMA query_only').fetchone()[0]


def test_auto_only_after_baseline_and_consent(cloud, db, fake_decaid):
    url, calls, server = cloud
    _post(url + 'settings', dict(SETTINGS, automatic=True))
    stamp = utc_now_iso()
    fake_decaid.shots = {'0': espresso(0, stamp=stamp)}
    client = DecaidClient(fake_decaid.url)
    perform_sync(db, client, SOURCE)
    assert not coach.drain(db, server.config, SOURCE)
    fake_decaid.shots.update({'1': espresso(1, stamp=utc_now_iso()), '2': espresso(2)})
    perform_sync(db, client, SOURCE)
    assert not calls and coach.drain(db, server.config, SOURCE)
    assert len(calls) == 1 and _post(url + 'cached', identity(db))[1]['cached']
    fake_decaid.shots['1']['annotations']['espressoNotes'] = 'changed'
    perform_sync(db, client, SOURCE)
    assert not coach.drain(db, server.config, SOURCE)
    fake_decaid.shots['3'] = espresso(3, stamp=utc_now_iso())
    perform_sync(db, client, SOURCE)
    _post(url + 'settings', dict(SETTINGS, version=1))
    assert not coach.drain(db, server.config, SOURCE) and len(calls) == 1


def test_automatic_worker_processes_queued_shots_before_sleeping(db, db_path, fake_decaid, monkeypatch):
    config = load_config({'QUALITY_LAB_DB': str(db_path), 'QUALITY_LAB_SOURCE_ID': SOURCE,
                          'QUALITY_LAB_AI_BASE_URL': 'https://fixture.invalid/v1', 'QUALITY_LAB_AI_API_KEY': KEY})
    sync(db, fake_decaid, ['00:00Z'])
    llm.save(db, config, SOURCE, dict(SETTINGS, automatic=True))
    fake_decaid.shots.update({str(i): espresso(i, stamp=utc_now_iso()) for i in (1, 2)})
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert db.execute('SELECT count(*) FROM ai_jobs').fetchone()[0] == 2
    monkeypatch.setattr(llm, 'send', lambda *_: result(REPORT))
    with QualityLabHTTPServer(config, ('127.0.0.1', 0)) as server:
        monkeypatch.setattr(server._stop_sync, 'wait', lambda _: server._stop_sync.set())
        server._ai_loop()
    assert db.execute('SELECT count(*) FROM ai_reports WHERE report IS NOT NULL').fetchone()[0] == 2
    assert not db.execute('SELECT * FROM ai_jobs').fetchall()


def test_transport_and_connection_probe(api, monkeypatch):
    base, server = api
    server.config = replace(server.config, ai_api_key=KEY, ai_base_url='https://fixture.invalid:8443/vendor/v1')
    url = base + '/api/v1/ai/'
    _post(url + 'settings', dict(SETTINGS, provider_hash=_json(url + 'settings')[2]['provider_hash']))
    closed = []

    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port) == ('fixture.invalid', 8443) and 0 < timeout <= 15

        def request(self, method, path, body, headers):
            assert method == 'POST' and path == '/vendor/v1/chat/completions'
            assert headers['Authorization'] == 'Bearer ' + KEY
            assert json.loads(body)['model'] == SETTINGS['model']
            assert KEY.encode() not in body

        def getresponse(self):
            response = BytesIO(raw)
            response.status = status
            return response

        def close(self):
            closed.append(True)

    monkeypatch.setattr(llm.http.client, 'HTTPSConnection', Connection)
    probe = dict(source_instance=SOURCE, ai_version=1)
    assert _post(url + 'test', dict(probe, ai_version=2))[0] == 409
    for status, raw in [(307, KEY.encode()), (200, b'{' * (llm.MAX_BYTES + 1)), (200, b'bad'),
                        (200, json.dumps(result({'ok': False})).encode()), (200, json.dumps(result(KEY)).encode())]:
        code, error = _post(url + 'test', probe)
        assert code == 502 and KEY not in str(error)
    raw = json.dumps(result({'ok': True})).encode()
    assert _post(url + 'test', probe)[0] == 200
    assert len(closed) == 6


def test_same_report_has_one_inflight_request(cloud, db, fake_decaid, monkeypatch):
    url, calls, _ = cloud
    sync(db, fake_decaid, ['00:00Z', '00:08Z'])
    _post(url + 'settings', SETTINGS)
    target = identity(db)
    started, finish = Event(), Event()

    def pause(*args):
        calls.append(True)
        started.set()
        assert finish.wait(5)
        return result(REPORT)

    monkeypatch.setattr(llm, 'send', pause)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(_post, url + 'report', target)
        try:
            assert started.wait(3)
            assert _post(url + 'cached', target)[1]['pending']
            assert _post(url + 'report', target)[1]['error']['code'] == 'ai_pending'
            assert len(calls) == 1
        finally:
            finish.set()
        assert first.result()[0] == 200


def test_tool_evidence_for_sparse_and_rated_history(db, fake_decaid):
    now = utc_now()
    fake_decaid.shots = {str(i): espresso(i, batch='private-batch', stamp=utc_now_iso(now - timedelta(minutes=8-i)))
                         for i in range(9)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    label(db, 0, 9, note='private-note', golden=True)
    for key in ('0', '8'):
        view = store.review_detail(db, SOURCE, key, False)
        results = {name: evidence.query(db, view, name) for name in evidence.TOOLS}
        assert 'private' not in str(results)
        if key == '0':
            assert not results['compare_previous'] and not results['get_bean_history']
        else:
            assert results['get_preferences']['top_1_rating']['id'] == '0'
            assert results['get_golden_shot']['golden_1_rating']['id'] == '0'
            assert results['find_similar_shots']['similar_1']['source'] == 'compare'
            assert results['get_bean_history']['bean_1_duration']['id'] == '7'
            assert results['get_baseline']['baseline_duration']['source'] == 'stats'
            assert results['get_drift']['drift_duration']['section'] == 'trend'


def test_preferences_preserve_feedback_without_inventing_a_rating(db, fake_decaid):
    now = utc_now()
    fake_decaid.shots = {str(i): espresso(i, stamp=utc_now_iso(now - timedelta(minutes=5-i))) for i in range(6)}
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    for index in range(3):
        label(db, index, index + 6)
    label(db, 3, None, satisfaction='happy', repeat=False, note='private-note')
    label(db, 4, None, satisfaction='excellent', issues=['scale'])
    label(db, 5, None, satisfaction='fair', preference='previous', previous_shot_id='3',
          previous_revision_id=identity(db, '3')['current_revision_id'])
    view = store.review_detail(db, SOURCE, '5', False)
    facts = evidence.query(db, view, 'get_preferences')
    assert facts['satisfaction']['value'] == '一般' and facts['preference']['value'] == '上一杯更好'
    assert facts['top_3_rating']['id'] == '0'
    assert facts['recent_1_satisfaction']['value'] == '满意' and facts['recent_1_satisfaction']['id'] == '3'
    assert facts['recent_1_repeat']['value'] == '否' and 'recent_1_rating' not in facts
    assert 'private' not in str(facts) and '非常满意' not in str(facts)
    assert 'satisfaction' not in evidence.shot_facts(view)
    label(db, 4, None, satisfaction='excellent')
    changed = store.review_detail(db, SOURCE, '5', False)
    assert 'preference' not in evidence.query(db, changed, 'get_preferences')
