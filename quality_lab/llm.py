from __future__ import annotations

import http.client
import logging
import os
import re
import sqlite3
import time
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from .canonical import canonical_json, sha256_hex, strict_json_loads
from .config import Config, ai_endpoint
from .time_utils import utc_now_iso

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ai_settings (
    source_instance TEXT PRIMARY KEY, version INTEGER NOT NULL, provider_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL, model TEXT NOT NULL, daily_limit INTEGER NOT NULL, auto_since TEXT
);
CREATE TABLE IF NOT EXISTS ai_providers (
    source_instance TEXT PRIMARY KEY, base_url TEXT NOT NULL, key_file TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_model_cache (
    source_instance TEXT NOT NULL, fingerprint TEXT NOT NULL, fetched_at TEXT NOT NULL, models TEXT NOT NULL,
    PRIMARY KEY (source_instance, fingerprint)
);
CREATE TABLE IF NOT EXISTS ai_usage (
    day TEXT PRIMARY KEY, calls INTEGER NOT NULL, tokens INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_reports (
    revision INTEGER PRIMARY KEY REFERENCES source_shot_revisions(id),
    digest TEXT NOT NULL, created_at TEXT NOT NULL, report TEXT
);
CREATE TABLE IF NOT EXISTS ai_jobs (
    revision INTEGER PRIMARY KEY REFERENCES source_shot_revisions(id), source_instance TEXT NOT NULL,
    settings_version INTEGER NOT NULL, queued_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS ai_new_shot AFTER UPDATE OF current_revision_id ON source_shots
WHEN OLD.current_revision_id IS NULL AND NEW.current_revision_id IS NOT NULL
BEGIN
    INSERT OR IGNORE INTO ai_jobs (revision, source_instance, settings_version, queued_at)
    SELECT NEW.current_revision_id, NEW.source_instance, a.version, NEW.first_seen_at
    FROM ai_settings a JOIN notification_baseline b USING (source_instance)
    WHERE a.source_instance=NEW.source_instance AND a.enabled AND NEW.shot_timestamp_utc>=a.auto_since
        AND julianday(NEW.first_seen_at)-julianday(NEW.shot_timestamp_utc) BETWEEN -1.0/1440 AND 1.0/48;
END;
"""
MAX_BYTES = 128 * 1024
MODEL_ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_./:+@-]{0,127}')
PROVIDER_FIELDS = {'base_url', 'api_key'}
VERSION_FIELDS = {'source_instance', 'version', 'provider_hash'}


class Error(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


def invalid():
    return Error(400, 'invalid_ai_request', '请检查 AI 设置、问题或所选记录。')


def changed():
    return Error(409, 'ai_changed', '设置或记录已更新，请刷新后再试。')


def malformed():
    return Error(502, 'ai_response', '模型回复格式或引用有误，请重试或更换模型。')


def json_content(message: dict):
    if not isinstance(message, dict) or message.get('refusal'):
        raise malformed()
    content = message.get('content')
    if isinstance(content, list):
        parts = []
        for part in content:
            if not isinstance(part, dict) or part.get('type') not in ('text', 'output_text'):
                raise malformed()
            text = part.get('text')
            if not isinstance(text, str):
                raise malformed()
            parts.append(text)
        content = ''.join(parts)
    if not isinstance(content, str):
        raise malformed()
    content = content.strip()
    fenced = re.fullmatch(r'```(?:json)?\s*([\s\S]*?)\s*```', content, re.IGNORECASE)
    if fenced:
        content = fenced.group(1).strip()
    try:
        return strict_json_loads(content)
    except (ValueError, TypeError, RecursionError):
        raise malformed() from None


def _key_directory(config: Config) -> Path:
    return config.db_path.with_name(config.db_path.name + '.ai-keys')


def _store_key(config: Config, key: str) -> str:
    folder = _key_directory(config)
    folder.mkdir(mode=0o700, exist_ok=True)
    with NamedTemporaryFile(dir=folder, prefix='key-', delete=False) as file:
        try:
            file.write(key.encode('ascii'))
            file.flush()
            os.fsync(file.fileno())
        except OSError:
            Path(file.name).unlink(missing_ok=True)
            raise
    return Path(file.name).name


def _remove_key(config: Config, filename: str | None) -> None:
    if filename and re.fullmatch(r'key-[\w-]+', filename):
        try:
            (_key_directory(config) / filename).unlink(missing_ok=True)
        except OSError:
            logging.getLogger(__name__).warning('could not remove unused AI credential')


def _load_settings(db, config: Config, source: str) -> tuple[Config, sqlite3.Row | None]:
    row = db.execute('''SELECT * FROM ai_settings LEFT JOIN ai_providers USING (source_instance)
                        WHERE source_instance=?''', (source,)).fetchone()
    if row is None or row['key_file'] is None:
        return config, row
    name = row['key_file']
    key = None
    if re.fullmatch(r'key-[\w-]+', name):
        try:
            value = (_key_directory(config) / name).read_text(encoding='ascii')
            if re.fullmatch(r'[!-~]+', value):
                key = value
        except (OSError, UnicodeError):
            pass
    return replace(config, ai_base_url=row['base_url'], ai_api_key=key), row


def _contains_key(value: str, key: str | None) -> bool:
    return bool(key and (key == value or len(key) >= 8 and key in value))


def _draft(current: Config, body: dict) -> Config:
    url, key = body['base_url'], body['api_key']
    if not isinstance(key, str) or not re.fullmatch(r'[!-~]{0,4096}', key):
        raise Error(400, 'ai_key', '请检查 API Key，密钥中不能包含空格或换行。')
    try:
        if not isinstance(url, str) or len(url) > 2048:
            raise ValueError
        url = ai_endpoint(url)
    except ValueError:
        raise Error(400, 'ai_url', '请输入 HTTP 或 HTTPS 接口地址，去掉账号、查询参数和片段。') from None
    if _contains_key(url, key) or _contains_key(url, current.ai_api_key):
        raise invalid()
    if not key and url == urlsplit(current.ai_base_url).geturl():
        return current
    return replace(current, ai_base_url=url, ai_api_key=key or None)


def _checked_provider(db, config, source, body):
    if body['source_instance'] != source or type(body['version']) is not int:
        raise invalid()
    current, row = _load_settings(db, config, source)
    if (body['version'] != (row['version'] if row else 0)
            or body['provider_hash'] != sha256_hex(current.ai_base_url)):
        raise changed()
    return current, row['key_file'] if row else None


def settings(db: sqlite3.Connection, config: Config, source: str) -> dict:
    config, row = _load_settings(db, config, source)
    usage = db.execute('SELECT calls, tokens FROM ai_usage WHERE day=local_day(?)', (utc_now_iso(),)).fetchone()
    configured = bool(config.ai_api_key)
    provider_hash = sha256_hex(config.ai_base_url)
    enabled = bool(configured and row and row['enabled'] and row['provider_hash'] == provider_hash)
    return dict(source_instance=source, version=row['version'] if row else 0,
                base_url=config.ai_base_url, custom_provider=bool(row and row['key_file'] is not None),
                provider=urlsplit(config.ai_base_url).hostname, provider_hash=provider_hash, configured=configured,
                enabled=enabled, automatic=bool(enabled and row['auto_since']),
                model=row['model'] if row else '', daily_limit=row['daily_limit'] if row else 30,
                calls=usage['calls'] if usage else 0, tokens=usage['tokens'] if usage else 0)


def save(db: sqlite3.Connection, config: Config, source: str, body: dict) -> dict:
    required = VERSION_FIELDS | {'enabled', 'model', 'daily_limit', 'automatic'}
    reset = body.get('reset_provider') is True
    if (set(body) not in (required, required | PROVIDER_FIELDS, required | {'reset_provider'})
            or type(body['enabled']) is not bool or type(body['automatic']) is not bool
            or ('reset_provider' in body and (not reset or body['enabled']))
            or (body['automatic'] and not body['enabled'])
            or type(body['daily_limit']) is not int or not 0 <= body['daily_limit'] <= 1000
            or not isinstance(body['model'], str)
            or (body['model'] or body['enabled']) and not MODEL_ID.fullmatch(body['model'])):
        raise invalid()
    new_file = None
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            current, old_file = _checked_provider(db, config, source, body)
            draft = _draft(current, body) if 'base_url' in body else current
            if reset:
                draft = config
            if not reset and not draft.ai_api_key and (body['enabled'] or current.ai_api_key):
                raise Error(409, 'ai_key_missing', '请填写此接口的 API Key。更换地址后需重新填写。')
            if _contains_key(body['model'], current.ai_api_key) or _contains_key(body['model'], draft.ai_api_key):
                raise invalid()
            if reset:
                db.execute('DELETE FROM ai_providers WHERE source_instance=?', (source,))
                db.execute('DELETE FROM ai_model_cache WHERE source_instance=?', (source,))
            elif draft is not current:
                try:
                    new_file = _store_key(config, draft.ai_api_key) if draft.ai_api_key else ''
                except OSError:
                    raise Error(503, 'ai_storage', '无法保存密钥，请检查数据目录写入权限和可用空间。') from None
                db.execute('INSERT OR REPLACE INTO ai_providers VALUES (?,?,?)', (source, draft.ai_base_url, new_file))
            db.execute('''INSERT OR REPLACE INTO ai_settings
                          (source_instance,version,provider_hash,enabled,model,daily_limit,auto_since)
                          VALUES (?,?,?,?,?,?,?)''',
                       (source, body['version'] + 1, sha256_hex(draft.ai_base_url), body['enabled'], body['model'],
                        body['daily_limit'], utc_now_iso() if body['automatic'] else None))
            db.execute('DELETE FROM ai_jobs WHERE source_instance=?', (source,))
            result = settings(db, config, source)
    except Exception:
        _remove_key(config, new_file)
        raise
    if reset or new_file is not None:
        _remove_key(config, old_file)
    return result


def enabled(db: sqlite3.Connection, config: Config, source: str, version: int) -> dict:
    state = settings(db, config, source)
    if not state['enabled']:
        raise Error(409, 'ai_disabled', '云端 AI 已关闭，请先在 AI 设置中启用。')
    if type(version) is not int or state['version'] != version:
        raise changed()
    return state


def _request(config: Config, path: str, timeout: float, max_bytes: int, payload: dict | None = None):
    url = urlsplit(config.ai_base_url)
    connection_type = http.client.HTTPConnection if url.scheme == 'http' else http.client.HTTPSConnection
    connection = connection_type(url.hostname, url.port or connection_type.default_port, timeout=timeout)
    headers = {'Accept': 'application/json'}
    if config.ai_api_key:
        headers['Authorization'] = 'Bearer ' + config.ai_api_key
    try:
        if payload is None:
            connection.request('GET', url.path + path, None, headers)
        else:
            headers['Content-Type'] = 'application/json'
            connection.request('POST', url.path + path, canonical_json(payload).encode(), headers)
        with connection.getresponse() as response:
            if response.status != 200:
                raise Error(502, 'ai_provider', f'模型服务返回 HTTP {response.status}，请检查密钥、模型和服务配额。')
            raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise malformed()
            return strict_json_loads(raw)
    finally:
        connection.close()


def send(config: Config, payload: dict, timeout: float) -> dict:
    return _request(config, '/chat/completions', timeout, MAX_BYTES, payload)


def _fetch_models(config: Config) -> list[dict]:
    try:
        response = _request(config, '/models', 12, 8 * 1024 * 1024)
    except (OSError, http.client.HTTPException):
        raise Error(502, 'ai_connection', '无法连接模型服务，请检查接口地址或稍后重试。') from None
    except (ValueError, RecursionError):
        raise malformed() from None
    rows = response.get('data') if isinstance(response, dict) else response
    if not isinstance(rows, list):
        raise malformed()
    found = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        model, name = row.get('id'), row.get('name')
        if not isinstance(model, str) or not MODEL_ID.fullmatch(model):
            continue
        name = name.strip() if isinstance(name, str) else ''
        if _contains_key(model, config.ai_api_key) or _contains_key(name, config.ai_api_key):
            continue
        found.setdefault(model, dict(id=model, name=name[:160]))
        if len(found) >= 5000:
            break
    if not found:
        raise Error(502, 'ai_models_empty', '服务商没有返回可用模型，可手动填写模型 ID。')
    return sorted(found.values(), key=lambda entry: entry['id'].lower())


def _cached_models(db, source, fingerprint):
    row = db.execute('SELECT models, fetched_at FROM ai_model_cache WHERE source_instance=? AND fingerprint=?',
                     (source, fingerprint)).fetchone()
    empty = dict(models=[], fetched_at=None)
    if not row:
        return empty
    try:
        entries = strict_json_loads(row['models'])
    except ValueError:
        return empty
    if not isinstance(entries, list) or not 1 <= len(entries) <= 5000:
        return empty
    for entry in entries:
        if (not isinstance(entry, dict) or not isinstance(entry.get('id'), str)
                or not MODEL_ID.fullmatch(entry['id']) or not isinstance(entry.get('name'), str)):
            return empty
    return dict(models=entries, fetched_at=row['fetched_at'])


def models(db: sqlite3.Connection, config: Config, source: str, body: dict) -> dict:
    if set(body) != VERSION_FIELDS | PROVIDER_FIELDS | {'refresh'} or type(body['refresh']) is not bool:
        raise invalid()
    started = utc_now_iso()
    with db:
        db.execute('BEGIN')
        current, _ = _checked_provider(db, config, source, body)
        draft = _draft(current, body)
        fingerprint = sha256_hex(canonical_json([draft.ai_base_url, draft.ai_api_key]))
        if not body['refresh']:
            return _cached_models(db, source, fingerprint)
    entries = _fetch_models(draft)
    with db:
        db.execute('BEGIN IMMEDIATE')
        _checked_provider(db, config, source, body)
        updated = db.execute('''INSERT INTO ai_model_cache VALUES (?,?,?,?)
                                ON CONFLICT(source_instance,fingerprint) DO UPDATE
                                SET fetched_at=excluded.fetched_at, models=excluded.models
                                WHERE excluded.fetched_at >= ai_model_cache.fetched_at''',
                             (source, fingerprint, started, canonical_json(entries)))
        if not updated.rowcount:
            return _cached_models(db, source, fingerprint)
        db.execute('''DELETE FROM ai_model_cache WHERE source_instance=? AND fingerprint IN
                      (SELECT fingerprint FROM ai_model_cache WHERE source_instance=?
                       ORDER BY fetched_at DESC LIMIT -1 OFFSET 8)''', (source, source))
    return dict(models=entries, fetched_at=started)


def complete(db: sqlite3.Connection, config: Config, state: dict, messages: list, deadline: float,
             tools: list | None = None) -> dict:
    payload = dict(model=state['model'], messages=messages, max_tokens=1500, response_format={'type': 'json_object'})
    if tools:
        payload['tools'] = tools
    with db:
        db.execute('BEGIN IMMEDIATE')
        enabled(db, config, state['source_instance'], state['version'])
        config, _ = _load_settings(db, config, state['source_instance'])
        timeout = min(25, deadline - time.monotonic())
        if timeout <= 0:
            raise Error(502, 'ai_timeout', '本次分析超时，请稍后重试。')
        day = db.execute('SELECT local_day(?)', (utc_now_iso(),)).fetchone()[0]
        if state['daily_limit']:
            reserved = db.execute('''INSERT INTO ai_usage (day, calls, tokens) VALUES (?,1,0)
                                     ON CONFLICT(day) DO UPDATE SET calls=calls+1 WHERE calls<?''',
                                  (day, state['daily_limit']))
        else:
            reserved = db.execute('''INSERT INTO ai_usage (day, calls, tokens) VALUES (?,1,0)
                                     ON CONFLICT(day) DO UPDATE SET calls=calls+1''', (day,))
        if not reserved.rowcount:
            raise Error(429, 'ai_limit', '已达到今日 API 调用上限。')
    try:
        response = send(config, payload, timeout)
        tokens = (response.get('usage') or {}).get('total_tokens')
        if type(tokens) is int and 0 < tokens <= 100_000_000:
            db.execute('UPDATE ai_usage SET tokens=tokens+? WHERE day=?', (tokens, day))
        message = response['choices'][0]['message']
        if not isinstance(message, dict) or config.ai_api_key in canonical_json(message):
            raise malformed()
        return message
    except (OSError, http.client.HTTPException):
        raise Error(502, 'ai_connection', '无法连接模型服务或请求超时。') from None
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        raise malformed() from None


def test_connection(db, config, source, body):
    state = enabled(db, config, source, body.get('ai_version'))
    if body != dict(source_instance=source, ai_version=state['version']):
        raise invalid()
    messages = [dict(role='user', content='Reply in JSON with {"ok":true}.')]
    message = complete(db, config, state, messages, time.monotonic() + 15)
    reply = json_content(message)
    if not isinstance(reply, dict) or reply.get('ok') is not True:
        raise malformed()
    return enabled(db, config, source, state['version'])
