import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from threading import Event, Thread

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


@pytest.mark.parametrize('content', [
    json.dumps({'ok': True}),
    '```' + 'json\n{"ok":true}\n' + '```',
    [{'type': 'text', 'text': '{'}, {'type': 'text', 'text': '"ok":true}'}],
    [{'type': 'output_text', 'text': '{"ok":true}'}],
])
def test_json_content_accepts_openai_compatible_text_shapes(content):
    assert llm.json_content({'content': content}) == {'ok': True}


@pytest.mark.parametrize('message', [
    {'content': None},
    {'content': '```' + 'json\nnot json\n' + '```'},
    {'content': [{'type': 'refusal', 'text': '拒绝'}]},
    {'content': [{'type': 'text', 'text': 42}]},
    {'content': '{"ok": true}', 'refusal': '不回答'},
])
def test_json_content_rejects_refusals_and_malformed_shapes(message):
    with pytest.raises(llm.Error, match='模型回复'):
        llm.json_content(message)


def test_report_retries_when_provider_ignores_json_mode(cloud, db, fake_decaid, monkeypatch):
    url, calls, _ = cloud
    sync(db, fake_decaid, ['00:00Z', '00:08Z'])
    _post(url + 'settings', SETTINGS)
    responses = iter([
        dict(choices=[dict(message=dict(role='assistant', content='# Markdown'))]),
        result(REPORT),
    ])
    sent = []

    def send(*args):
        sent.append(True)
        return next(responses)

    monkeypatch.setattr(llm, 'send', send)

    status, reply = _post(url + 'report', identity(db))

    assert status == 200 and reply['report']['observation']['text'].startswith('总时长')
    assert len(sent) == 2


def test_report_retries_when_provider_returns_wrong_report_shape(cloud, db, fake_decaid, monkeypatch):
    url, calls, _ = cloud
    sync(db, fake_decaid, ['00:00Z', '00:08Z'])
    _post(url + 'settings', SETTINGS)
    responses = iter([
        result(dict(summary='自定义格式', key_metrics=[])),
        result(REPORT),
    ])
    sent = []

    def send(*args):
        sent.append(True)
        return next(responses)

    monkeypatch.setattr(llm, 'send', send)

    status, reply = _post(url + 'report', identity(db))

    assert status == 200 and reply['report']['observation']['text'].startswith('总时长')
    assert len(sent) == 2


def test_report_retries_twice_when_provider_returns_markdown_then_wrong_shape(cloud, db, fake_decaid, monkeypatch):
    url, calls, _ = cloud
    sync(db, fake_decaid, ['00:00Z', '00:08Z'])
    _post(url + 'settings', SETTINGS)
    responses = iter([
        dict(choices=[dict(message=dict(role='assistant', content='# Markdown'))]),
        result(dict(summary='自定义格式', key_metrics=[])),
        result(REPORT),
    ])
    sent = []

    def send(*args):
        sent.append(True)
        return next(responses)

    monkeypatch.setattr(llm, 'send', send)

    status, reply = _post(url + 'report', identity(db))

    assert status == 200 and reply['report']['observation']['text'].startswith('总时长')
    assert len(sent) == 3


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
        assert db.execute('PRAGMA user_version').fetchone()[0] == store.SCHEMA_VERSION
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        assert reviews.events(db, SOURCE, '1') == before
        assert not llm.settings(db, load_config({}), SOURCE)['enabled']
        assert not db.execute('SELECT * FROM ai_jobs').fetchall()


@pytest.mark.parametrize('bad', ['ftp://example.org', 'https://user:private@example.org/v1',
                                 'https://example.org/hello?key=test', 'https://example.org:123456'])
def test_environment_configuration(bad):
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
                    dict(automatic='false'), dict(model=' x '), dict(model=KEY), dict(daily_limit=-1)]:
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


def test_v7_upgrade_keeps_operator_consent_and_usage(db, db_path):
    config = load_config({'QUALITY_LAB_DB': str(db_path), 'QUALITY_LAB_AI_API_KEY': KEY,
                          'QUALITY_LAB_AI_BASE_URL': 'https://fixture.invalid/v1'})
    db.execute('DROP TABLE ai_providers')
    db.execute('DROP TABLE ai_model_cache')
    db.execute('PRAGMA user_version=7')
    db.execute('INSERT INTO ai_settings VALUES (?,4,?,1,?,20,NULL)',
               (SOURCE, SETTINGS['provider_hash'], SETTINGS['model']))
    db.execute('INSERT INTO ai_usage VALUES (local_day(?),2,90)', (utc_now_iso(),))
    store.init_db(db)
    store.init_db(db)
    state = llm.settings(db, config, SOURCE)
    assert db.execute('PRAGMA user_version').fetchone()[0] == store.SCHEMA_VERSION
    assert state['enabled'] and not state['custom_provider'] and state['version'] == 4
    assert state['calls'] == 2 and state['tokens'] == 90
    assert KEY not in str(state)


def test_web_credentials_work_without_restart_and_stay_private(api, db, db_path, monkeypatch):
    base, server = api
    url = base + '/api/v1/ai/'
    initial = _json(url + 'settings')[2]
    assert not initial['configured'] and initial['base_url'] == 'https://api.openai.com/v1'
    edit = dict(SETTINGS, provider_hash=initial['provider_hash'], base_url='https://fixture.invalid/v1/', api_key=KEY)
    assert _post(url + 'settings', dict(edit, api_key=''))[0] == 409
    status, saved = _post(url + 'settings', edit)
    assert status == 200 and saved['custom_provider'] and saved['enabled']
    assert saved['base_url'] == 'https://fixture.invalid/v1' and KEY not in str(saved)
    assert _post(url + 'settings', edit)[0] == 409
    assert KEY not in '\n'.join(db.iterdump())
    keys = list(db_path.parent.glob('*.ai-keys/*'))
    assert len(keys) == 1 and keys[0].stat().st_mode & 0o077 == 0
    config = load_config({'QUALITY_LAB_DB': str(db_path)})
    assert llm.settings(db, config, SOURCE) == saved
    assert not llm.settings(db, config, 'other')['configured']
    seen = []

    def send(active, payload, timeout):
        seen.append((active.ai_base_url, active.ai_api_key))
        return result({'ok': True})

    monkeypatch.setattr(llm, 'send', send)
    update = dict(edit, provider_hash=saved['provider_hash'], version=1, api_key='', daily_limit=4)
    assert _post(url + 'settings', dict(update, base_url='http://fixture.invalid/v1'))[0] == 409
    assert _post(url + 'settings', dict(update, base_url='https://other.invalid/v1'))[0] == 409
    assert _post(url + 'settings', dict(update, base_url='https://other.invalid/v1', enabled=False))[0] == 409
    assert _post(url + 'settings', update)[0] == 200
    assert _post(url + 'test', dict(source_instance=SOURCE, ai_version=2))[0] == 200
    assert seen == [('https://fixture.invalid/v1', KEY)]
    assert not server.config.ai_api_key
    assert _post(url + 'settings', dict(update, version=2, api_key=KEY+'-new'))[0] == 200
    assert not keys[0].exists()
    assert _post(url + 'test', dict(source_instance=SOURCE, ai_version=3))[0] == 200
    assert seen[-1] == ('https://fixture.invalid/v1', KEY+'-new')
    reset = dict(SETTINGS, version=3, enabled=False, reset_provider=True)
    status, restored = _post(url + 'settings', reset)
    assert status == 200 and not restored['configured'] and not restored['enabled']
    assert not list(db_path.parent.glob('*.ai-keys/*'))


def test_failed_provider_save_rolls_back_credentials_and_settings(api, db, db_path):
    url = api[0] + '/api/v1/ai/settings'
    initial = _json(url)[2]
    edit = dict(SETTINGS, provider_hash=initial['provider_hash'], base_url='https://fixture.invalid/v1', api_key=KEY)
    db_path.with_name(db_path.name + '.ai-keys').touch()
    code, error = _post(url, edit)
    assert code == 503 and KEY not in str(error)
    assert _json(url)[2] == initial and not db.execute('SELECT * FROM ai_providers').fetchall()


def test_existing_https_endpoint_keeps_its_saved_identity(cloud):
    url, _, server = cloud
    endpoint = 'HTTPS://fixture.invalid/v1'
    config = load_config({'QUALITY_LAB_AI_BASE_URL': endpoint, 'QUALITY_LAB_AI_API_KEY': KEY})
    server.config = replace(server.config, ai_base_url=config.ai_base_url)
    prior = dict(SETTINGS, provider_hash=sha256_hex(endpoint), base_url='https://fixture.invalid/v1', api_key='')
    assert _post(url + 'settings', prior)[0] == 200
    saved = _json(url + 'settings')[2]
    assert saved['enabled'] and saved['provider_hash'] == prior['provider_hash']


def test_http_default_warns_without_logging_credentials_or_address(caplog):
    config = load_config({'QUALITY_LAB_AI_BASE_URL': 'HTTP://[::1]:8000/ModelAPI/v1/', 'QUALITY_LAB_AI_API_KEY': KEY})
    assert config.ai_base_url == 'http://[::1]:8000/ModelAPI/v1'
    with QualityLabHTTPServer(config, ('127.0.0.1', 0)):
        assert 'unencrypted HTTP' in caplog.text
        assert KEY not in caplog.text and 'ModelAPI' not in caplog.text
    caplog.clear()
    with QualityLabHTTPServer(replace(config, ai_api_key=None), ('127.0.0.1', 0)):
        assert not caplog.records
    with QualityLabHTTPServer(replace(config, ai_base_url='https://example.org/v1'), ('127.0.0.1', 0)):
        assert not caplog.records


@pytest.mark.parametrize('scheme,port', [('http', 80), ('https', 443)])
def test_ipv6_provider_uses_protocol_default_port(scheme, port, monkeypatch):
    config = load_config({'QUALITY_LAB_AI_BASE_URL': f'{scheme}://[::1]/v1'})

    def check_request(connection, method, path, body, headers):
        assert (connection.host, connection.port) == ('::1', port)
        assert method == 'GET' and path == '/v1/models'
        raise ConnectionRefusedError

    monkeypatch.setattr(llm.http.client.HTTPConnection, 'request', check_request)
    with pytest.raises(ConnectionRefusedError):
        llm._request(config, '/models', 1, 1024)


def test_http_provider_models_and_connection(api):
    requests = []

    class Provider(BaseHTTPRequestHandler):
        def reply(self, payload):
            requests.append((self.command, self.path, self.headers.get('Authorization')))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_GET(self):
            self.reply({'data': [{'id': SETTINGS['model']}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            self.reply(result({'ok': body['model'] == SETTINGS['model']}))

    url = api[0] + '/api/v1/ai/'
    with HTTPServer(('127.0.0.1', 0), Provider) as provider:
        endpoint = f'http://127.0.0.1:{provider.server_port}/vendor/v1'
        assert load_config({'QUALITY_LAB_AI_BASE_URL': endpoint + '/'}).ai_base_url == endpoint
        initial = _json(url + 'settings')[2]
        draft = dict(base_url=endpoint + '/', api_key=KEY, provider_hash=initial['provider_hash'])
        thread = Thread(target=provider.serve_forever, kwargs={'poll_interval': 0.05})
        thread.start()
        try:
            listing = dict(draft, source_instance=SOURCE, version=0, refresh=True)
            code, catalog = _post(url + 'models', listing)
            assert code == 200 and catalog['models'] == [{'id': SETTINGS['model'], 'name': ''}]
            code, saved = _post(url + 'settings', dict(SETTINGS, **draft))
            assert code == 200 and saved['base_url'] == endpoint
            switch = dict(SETTINGS, provider_hash=saved['provider_hash'], version=1, api_key='',
                          base_url=endpoint.replace('http:', 'https:'))
            assert _post(url + 'settings', switch)[0] == 409
            catalog_request = dict(listing, version=1, provider_hash=saved['provider_hash'], refresh=False)
            assert _post(url + 'models', dict(catalog_request, base_url=switch['base_url']))[1]['models'] == []
            assert _post(url + 'models', dict(catalog_request, base_url=endpoint.replace('http:', 'HTTP:')))[1] == catalog
            assert _post(url + 'test', dict(source_instance=SOURCE, ai_version=1))[0] == 200
        finally:
            provider.shutdown()
            thread.join()
    assert requests == [('GET', '/vendor/v1/models', 'Bearer ' + KEY),
                        ('POST', '/vendor/v1/chat/completions', 'Bearer ' + KEY)]


def test_provider_models_preview_cache_and_isolation(cloud, db, monkeypatch):
    url, calls, server = cloud
    requests = []
    payload = {'data': [{'id': 'vendor/a:free', 'name': '咖啡模型'}, {'id': 'vendor/a:free'},
                        {'id': 'M-2'}, {}, {'id': 'x y'}, {'id': 'ignored', 'name': KEY}]}
    status = 200

    class Connection(llm.http.client.HTTPSConnection):
        def __init__(self, host, port, timeout):
            self.host = host
            assert 0 < timeout <= 15

        def request(self, method, path, body, headers):
            assert method == 'GET' and body is None
            requests.append((self.host, path, headers.get('Authorization')))

        def getresponse(self):
            response = BytesIO(json.dumps(payload).encode())
            response.status = status
            return response

        def close(self):
            pass

    monkeypatch.setattr(llm.http.client, 'HTTPSConnection', Connection)
    draft = dict(source_instance=SOURCE, version=0, provider_hash=SETTINGS['provider_hash'],
                 base_url='https://fixture.invalid/v1', api_key='', refresh=False)
    assert _post(url+'models', draft)[1]['models'] == [] and not requests
    code, listing = _post(url+'models', dict(draft, refresh=True))
    assert code == 200 and listing['fetched_at'] and KEY not in str(listing)
    assert {row['id'] for row in listing['models']} == {'vendor/a:free', 'M-2'}
    assert len(listing['models']) == 2 and '咖啡模型' in str(listing)
    assert requests == [('fixture.invalid', '/v1/models', 'Bearer '+KEY)]
    assert _post(url+'models', draft)[1] == listing and len(requests) == 1
    assert _post(url+'models', dict(draft, api_key='different'))[1]['models'] == []
    other = dict(draft, base_url='https://another.invalid/api/v1')
    assert _post(url+'models', other)[1]['models'] == []
    assert _post(url+'models', dict(other, refresh=True))[0] == 200
    assert requests[-1] == ('another.invalid', '/api/v1/models', None)
    assert _post(url+'models', dict(other, api_key='draft-key', refresh=True))[0] == 200
    assert requests[-1][-1] == 'Bearer draft-key'
    assert not calls and not _json(url+'settings')[2]['enabled']
    assert _post(url+'settings', dict(SETTINGS, base_url=other['base_url'], api_key='draft-key'))[0] == 200
    assert _post(url+'models', draft)[0] == 409
    current = dict(other, version=1, provider_hash=sha256_hex(other['base_url']))
    cached = _post(url+'models', current)[1]
    assert cached['models'] and len(requests) == 3
    for status, payload in [(307, {}), (403, {}), (200, {}), (200, {'data': []})]:
        assert _post(url+'models', dict(current, refresh=True))[0] == 502
        assert _post(url+'models', current)[1] == cached
    assert _json(url+'settings')[2]['calls'] == 0
    assert 'draft-key' not in '\n'.join(db.iterdump())


def test_damaged_model_cache_can_be_read_and_refreshed(cloud, db, monkeypatch):
    url, _, _ = cloud
    draft = dict(source_instance=SOURCE, version=0, provider_hash=SETTINGS['provider_hash'],
                 base_url='https://fixture.invalid/v1', api_key='', refresh=False)
    entries = [{'id': 'vendor/example', 'name': '示例'}]
    monkeypatch.setattr(llm, '_fetch_models', lambda config: entries)
    assert _post(url + 'models', dict(draft, refresh=True))[1]['models'] == entries
    for damaged in ('[', '{}', '[null]', '[{"id": 42}]', '[{"id":"test","name":false}]'):
        with db:
            db.execute('UPDATE ai_model_cache SET models=?', (damaged,))
        assert _post(url + 'models', draft) == (200, {'models': [], 'fetched_at': None})
    refreshed = _post(url + 'models', dict(draft, refresh=True))
    assert refreshed[1]['models'] == entries and _post(url + 'models', draft) == refreshed


def test_model_request_rejects_bad_or_stale_input_before_network(cloud, monkeypatch):
    url, _, _ = cloud
    monkeypatch.setattr(llm, '_request', lambda *a, **kw: pytest.fail('unexpected request'))
    draft = dict(source_instance=SOURCE, version=0, provider_hash=SETTINGS['provider_hash'],
                 base_url='https://fixture.invalid/v1', api_key='', refresh=True)
    for bad in [{'api_key': 'bad\nheader'}, {'base_url': 'ftp://example.org'}, {'refresh': 'true'},
                {'base_url': 'https://example.org/?key=x'}, {'base_url': 'https://name@example.org'},
                {'base_url': 'http://example.org/?key=x'}, {'base_url': 'http://name@example.org'},
                {'base_url': 'http://example.org/v1#fragment'}, {'base_url': 'http://example.org:0'},
                {'source_instance': 'elsewhere'}, {'api_key': None}]:
        assert _post(url + 'models', dict(draft, **bad))[0] == 400
    assert _post(url + 'models', dict(draft, version=2))[0] == 409


def test_late_catalog_response_observes_newer_refresh_and_settings(cloud, monkeypatch):
    url, _, _ = cloud
    draft = dict(source_instance=SOURCE, version=0, provider_hash=SETTINGS['provider_hash'],
                 base_url='https://fixture.invalid/v1', api_key='', refresh=True)
    started, resume = Event(), Event()

    def fetch(config):
        if started.is_set():
            return [{'id': 'new', 'name': ''}]
        started.set()
        assert resume.wait(3)
        return [{'id': 'old', 'name': ''}]

    monkeypatch.setattr(llm, '_fetch_models', fetch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        slow = pool.submit(_post, url + 'models', draft)
        assert started.wait(2)
        latest = _post(url + 'models', draft)
        resume.set()
        assert latest[1]['models'][0]['id'] == 'new'
        assert slow.result() == latest == _post(url + 'models', dict(draft, refresh=False))
        started.clear()
        resume.clear()
        slow = pool.submit(_post, url + 'models', draft)
        assert started.wait(2)
        assert _post(url + 'settings', dict(SETTINGS, enabled=False, reset_provider=True))[0] == 200
        resume.set()
        assert slow.result()[0] == 409
        assert _post(url + 'models', dict(draft, version=1, refresh=False))[1]['models'] == []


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


def test_zero_daily_limit_disables_quota(cloud, monkeypatch):
    url, _, _ = cloud
    _post(url + 'settings', dict(SETTINGS, daily_limit=0))
    monkeypatch.setattr(llm, 'send', lambda *_: result({'ok': True}))
    with ThreadPoolExecutor(3) as pool:
        replies = list(pool.map(lambda _: _post(url + 'test', dict(source_instance=SOURCE, ai_version=1)), range(3)))
    assert [status for status, _ in replies] == [200, 200, 200]
    assert _json(url + 'settings')[2]['daily_limit'] == 0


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


@pytest.mark.parametrize('web_key', [False, True])
def test_automatic_worker_processes_queued_shots_before_sleeping(db, db_path, fake_decaid, monkeypatch, web_key):
    config = load_config({'QUALITY_LAB_DB': str(db_path), 'QUALITY_LAB_SOURCE_ID': SOURCE,
                          'QUALITY_LAB_AI_BASE_URL': 'https://fixture.invalid/v1', 'QUALITY_LAB_AI_API_KEY': '' if web_key else KEY})
    sync(db, fake_decaid, ['00:00Z'])
    provider = dict(base_url=config.ai_base_url, api_key=KEY) if web_key else {}
    llm.save(db, config, SOURCE, dict(SETTINGS, automatic=True, **provider))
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
