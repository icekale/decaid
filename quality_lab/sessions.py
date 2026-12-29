from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import timedelta

from .canonical import canonical_json, sha256_hex
from .time_utils import parse_iso_datetime

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS session_settings (
    source_instance TEXT PRIMARY KEY, gap_minutes INTEGER NOT NULL, version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS session_boundaries (
    source_instance TEXT NOT NULL, before_revision INTEGER NOT NULL REFERENCES source_shot_revisions(id),
    after_revision INTEGER NOT NULL REFERENCES source_shot_revisions(id),
    action TEXT NOT NULL CHECK(action IN ('split','merge')),
    PRIMARY KEY (source_instance, before_revision, after_revision)
);
CREATE TABLE IF NOT EXISTS session_setups (
    source_instance TEXT NOT NULL, first_revision INTEGER NOT NULL REFERENCES source_shot_revisions(id),
    batch TEXT NOT NULL, PRIMARY KEY (source_instance, first_revision),
    FOREIGN KEY (source_instance, batch) REFERENCES bean_batches(source_instance, batch)
);
"""


class Conflict(Exception):
    pass


def _digest(value) -> str:
    return sha256_hex(canonical_json(value))


def snapshot(db: sqlite3.Connection, source: str) -> dict:
    settings = db.execute('SELECT gap_minutes, version FROM session_settings WHERE source_instance=?',
                          (source,)).fetchone()
    gap, version = settings or (30, 0)
    boundaries = {(a, b): action for a, b, action in db.execute(
        'SELECT before_revision, after_revision, action FROM session_boundaries WHERE source_instance=?', (source,))}
    setups = dict(db.execute('SELECT first_revision, batch FROM session_setups WHERE source_instance=?', (source,)))
    rows = db.execute('''SELECT source_shot_id, current_revision_id, version, shot_timestamp_utc, recipe
                         FROM lab_shots WHERE source_instance=? AND eligible
                         ORDER BY shot_timestamp_utc, source_shot_id''', (source,)).fetchall()
    counts = Counter(row['shot_timestamp_utc'] for row in rows)
    groups = []
    edges = []
    previous = None
    ambiguous = 0
    for key, revision, _, stamp, recipe in rows:
        if not stamp or counts[stamp] > 1:
            previous = None
            ambiguous += 1
            continue
        time = parse_iso_datetime(stamp)
        join = False
        if previous:
            prior_key, prior_rev, prior_time, prior_recipe = previous
            override = boundaries.get((prior_rev, revision))
            same = prior_recipe == recipe
            near = time - prior_time <= timedelta(minutes=gap)
            join = override == 'merge' if override else same and near
            edges.append(dict(before=prior_key, after=key, override=override, same_recipe=same))
        if not join:
            groups.append({'ids': [], 'batch': setups.get(revision)})
        groups[-1]['ids'].append(key)
        previous = key, revision, time, recipe
    beans = [json.loads(row[0]) for row in db.execute(
        'SELECT details FROM bean_batches WHERE source_instance=? ORDER BY batch', (source,))]
    token = _digest([source, version, [list(row) for row in rows], beans])
    return dict(groups=groups[::-1], edges=edges, gap_minutes=gap, ambiguous=ambiguous, token=token, beans=beans)


def save(db: sqlite3.Connection, source: str, payload: dict) -> dict:
    if not isinstance(payload, dict) or payload.get('source_instance') != source:
        raise ValueError('invalid session source')
    action = payload.get('action')
    fields = {'source_instance', 'token', 'action'}
    if action == 'gap':
        fields.add('minutes')
    elif action == 'setup':
        fields.update(('first', 'batch'))
    elif action in ('split', 'merge', 'auto'):
        fields.update(('before', 'after'))
    else:
        raise ValueError('invalid session action')
    if fields != payload.keys() or not isinstance(payload['token'], str):
        raise ValueError('invalid session request')
    current = snapshot(db, source)
    if current['token'] != payload['token']:
        raise Conflict
    gap = current['gap_minutes']
    if action == 'gap':
        gap = payload['minutes']
        if type(gap) is not int or not 1 <= gap <= 1440:
            raise ValueError('invalid gap')
    elif action == 'setup':
        first, batch = payload['first'], payload['batch']
        if not any(g['ids'][0] == first for g in current['groups']):
            raise Conflict
        if batch is not None and not any(b['batch'] == batch for b in current['beans']):
            raise ValueError('unknown batch')
        revision = _revision(db, source, first)
        db.execute('DELETE FROM session_setups WHERE source_instance=? AND first_revision=?', (source, revision))
        if batch is not None:
            db.execute('INSERT INTO session_setups VALUES (?,?,?)', (source, revision, batch))
    else:
        before, after = payload['before'], payload['after']
        if not any(e['before'] == before and e['after'] == after for e in current['edges']):
            raise Conflict
        keys = (source, _revision(db, source, before), _revision(db, source, after))
        db.execute('DELETE FROM session_boundaries WHERE source_instance=? AND before_revision=? AND after_revision=?', keys)
        if action != 'auto':
            db.execute('INSERT INTO session_boundaries VALUES (?,?,?,?)', (*keys, action))
    db.execute('''INSERT INTO session_settings VALUES (?,?,1) ON CONFLICT(source_instance)
                  DO UPDATE SET gap_minutes=excluded.gap_minutes, version=version+1''', (source, gap))
    return {'source_instance': source, 'action': action}


def _revision(db, source, key):
    return db.execute('SELECT current_revision_id FROM source_shots WHERE source_instance=? AND source_shot_id=?',
                      (source, key)).fetchone()[0]


def _suggestion(batch, beans, prior, current):
    if not batch:
        return {}
    bean = next((b for b in beans if b['batch'] == batch), None)
    if not bean or (current['lot'] and current['lot'] != batch):
        return {}
    coffee = (current['coffee'] or '').strip()
    if not current['lot'] and coffee and coffee != bean['name']:
        return {}
    if bean.get('roast_date') and (current['day'] or '') < bean['roast_date']:
        return {}
    proposed = {'coffee_batch': batch, 'grinder': bean.get('grinder'),
                'grind_setting': bean.get('grind_setting'), 'dose_g': bean.get('dose')}
    if prior and prior['lot'] == batch:
        last = json.loads(prior['review_json'] or '{}')
        if prior['mill']:
            if prior['mill'] != proposed['grinder']:
                proposed.pop('grind_setting')
            proposed['grinder'] = prior['mill']
            setting = last.get('grind_setting')
            if not setting and prior['mill'] == prior['grinder']:
                setting = prior['setting']
            if setting:
                proposed['grind_setting'] = setting
        if 'dose_g' in last:
            proposed['dose_g'] = last['dose_g']
    if current['mill'] and current['mill'] != proposed['grinder']:
        proposed.pop('grind_setting', None)
    saved = json.loads(current['review_json'] or '{}')
    filled = {'coffee_batch': current['lot'], 'grinder': current['mill'],
              'grind_setting': current['setting'], 'dose_g': current['actual_dose_weight']}
    return {k: v for k, v in proposed.items() if v and not filled[k] and k not in saved}


def matches(previous: dict | None, review: dict) -> bool:
    return bool(previous and review.get('previous_shot_id') == previous['source_shot_id']
                and review.get('previous_revision_id') == previous['current_revision_id'])


def detail(db: sqlite3.Connection, source: str, key: str, review: dict) -> dict:
    data = snapshot(db, source)
    group = next((g for g in data['groups'] if key in g['ids']), None)
    result = dict(previous=None, preference_stale=bool(review.get('preference')), suggestion={})
    if not group:
        return result
    index = group['ids'].index(key)
    prior_key = group['ids'][index - 1] if index else None
    rows = db.execute('''SELECT source_shot_id,current_revision_id,shot_timestamp,lot,coffee,mill,grinder,setting,
                         actual_dose_weight,review_json,local_day(shot_timestamp) AS day FROM lab_shots
                         WHERE source_instance=? AND source_shot_id IN (?,?)''', (source, key, prior_key))
    by_id = {r['source_shot_id']: r for r in rows}
    prior = by_id.get(prior_key)
    if prior:
        result['previous'] = {k: prior[k] for k in ('source_shot_id', 'current_revision_id', 'shot_timestamp')}
        result['preference_stale'] = bool(review.get('preference') and not matches(result['previous'], review))
    result['position'] = index + 1
    result['count'] = len(group['ids'])
    result['batch'] = group['batch']
    result['suggestion'] = _suggestion(group['batch'], data['beans'], prior, by_id[key])
    if result['suggestion']:
        result['setup_token'] = _digest([source, key, group['ids'][0], group['batch'],
                                         result['previous'], result['suggestion']])
    return result
