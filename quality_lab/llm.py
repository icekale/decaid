from __future__ import annotations

import http.client
import re
import sqlite3
import time
from urllib.parse import urlsplit

from .canonical import canonical_json, sha256_hex, strict_json_loads
from .config import Config
from .time_utils import utc_now_iso

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ai_settings (
    source_instance TEXT PRIMARY KEY, version INTEGER NOT NULL, provider_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL, model TEXT NOT NULL, daily_limit INTEGER NOT NULL, auto_since TEXT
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


def settings(db: sqlite3.Connection, config: Config, source: str) -> dict:
    row = db.execute('SELECT * FROM ai_settings WHERE source_instance=?', (source,)).fetchone()
    usage = db.execute('SELECT calls, tokens FROM ai_usage WHERE day=local_day(?)', (utc_now_iso(),)).fetchone()
    configured = bool(config.ai_api_key)
    provider_hash = sha256_hex(config.ai_base_url)
    enabled = bool(configured and row and row['enabled'] and row['provider_hash'] == provider_hash)
    return dict(source_instance=source, version=row['version'] if row else 0,
                provider=urlsplit(config.ai_base_url).hostname, provider_hash=provider_hash, configured=configured,
                enabled=enabled, automatic=bool(enabled and row['auto_since']),
                model=row['model'] if row else '', daily_limit=row['daily_limit'] if row else 30,
                calls=usage['calls'] if usage else 0, tokens=usage['tokens'] if usage else 0)


def save(db: sqlite3.Connection, config: Config, source: str, body: dict) -> dict:
    if (set(body) != {'source_instance', 'enabled', 'model', 'daily_limit', 'automatic', 'version', 'provider_hash'}
            or body['source_instance'] != source or type(body['version']) is not int
            or type(body['enabled']) is not bool or type(body['automatic']) is not bool
            or (body['automatic'] and not body['enabled'])
            or type(body['daily_limit']) is not int or not 1 <= body['daily_limit'] <= 1000
            or not isinstance(body['model'], str) or body['model'] == config.ai_api_key
            or (body['model'] or body['enabled']) and not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_./:+@-]{0,127}', body['model'])):
        raise invalid()
    if body['enabled'] and not config.ai_api_key:
        raise Error(409, 'ai_key_missing', '请先在服务端配置 API 密钥。')
    with db:
        db.execute('BEGIN IMMEDIATE')
        current = settings(db, config, source)
        if current['version'] != body['version'] or current['provider_hash'] != body['provider_hash']:
            raise changed()
        db.execute('''INSERT OR REPLACE INTO ai_settings
                      (source_instance,version,provider_hash,enabled,model,daily_limit,auto_since)
                      VALUES (?,?,?,?,?,?,?)''',
                   (source, body['version'] + 1, current['provider_hash'], body['enabled'], body['model'],
                    body['daily_limit'], utc_now_iso() if body['automatic'] else None))
        db.execute('DELETE FROM ai_jobs WHERE source_instance=?', (source,))
        return settings(db, config, source)


def enabled(db: sqlite3.Connection, config: Config, source: str, version: int) -> dict:
    state = settings(db, config, source)
    if not state['enabled']:
        raise Error(409, 'ai_disabled', '云端 AI 已关闭，请先在 AI 设置中启用。')
    if type(version) is not int or state['version'] != version:
        raise changed()
    return state


def send(config: Config, payload: dict, timeout: float) -> dict:
    url = urlsplit(config.ai_base_url)
    connection = http.client.HTTPSConnection(url.hostname, url.port, timeout=timeout)
    try:
        connection.request('POST', url.path + '/chat/completions', canonical_json(payload).encode(),
                           {'Authorization': 'Bearer ' + config.ai_api_key, 'Content-Type': 'application/json'})
        with connection.getresponse() as response:
            if response.status != 200:
                raise Error(502, 'ai_provider', f'模型服务返回 HTTP {response.status}，请检查密钥、模型和服务配额。')
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise malformed()
            return strict_json_loads(raw)
    finally:
        connection.close()


def complete(db: sqlite3.Connection, config: Config, state: dict, messages: list, deadline: float,
             tools: list | None = None) -> dict:
    payload = dict(model=state['model'], messages=messages, max_tokens=1500, response_format={'type': 'json_object'})
    if tools:
        payload['tools'] = tools
    with db:
        db.execute('BEGIN IMMEDIATE')
        enabled(db, config, state['source_instance'], state['version'])
        timeout = min(25, deadline - time.monotonic())
        if timeout <= 0:
            raise Error(502, 'ai_timeout', '本次分析超时，请稍后重试。')
        day = db.execute('SELECT local_day(?)', (utc_now_iso(),)).fetchone()[0]
        reserved = db.execute('''INSERT INTO ai_usage (day, calls, tokens) VALUES (?,1,0)
                                 ON CONFLICT(day) DO UPDATE SET calls=calls+1 WHERE calls<?''',
                              (day, state['daily_limit']))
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
    try:
        reply = strict_json_loads(message.get('content'))
    except ValueError:
        raise malformed() from None
    if not isinstance(reply, dict) or reply.get('ok') is not True:
        raise malformed()
    return enabled(db, config, source, state['version'])
