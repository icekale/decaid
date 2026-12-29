import test from 'node:test';
import assert from 'node:assert/strict';
import { checkComparison, checkupInterval, dialLabel, sameShot, signed, trendNotes } from '../ui/report.js';

test('checkup focuses the original chart event, pouring segment or full curve', () => {
  const event = { kind: 'low_flow', start: 4, end: 6 };
  const view = { curve: [{ time: 0 }, { time: 22 }], diagnostics: { events: [event] },
    report: { segments: { pouring: [3, 22] } } };
  assert.equal(checkupInterval(view, 'flow', { ...event }), event);
  assert.deepEqual(checkupInterval(view, 'resistance'), { start: 3, end: 22 });
  assert.deepEqual(checkupInterval(view, 'temperature'), { start: 0, end: 22 });
});

test('comparison requires the active source, shot, revision and saved review', () => {
  const row = { source_shot_id: 'a/b', current_revision_id: 4, version: 0 };
  const active = { ...row, source_instance: 'one' };
  assert.ok(sameShot(active, { ...active }));
  assert.ok(sameShot(row, active, 'one'));
  assert.ok(!sameShot(row, active, 'two'));
  for (const change of [{ source_instance: 'two' }, { source_shot_id: 'b' }, { current_revision_id: 5 }, { version: 1 }]) {
    assert.ok(!sameShot(active, { ...active, ...change }));
  }
});

test('comparison blocks a stale or ineligible shot on either side of a report', () => {
  const view = { source_instance: 'A', source_shot_id: '1', current_revision_id: 1, version: 2, bean: { eligible: true } };
  const expected = { source_shot_id: '2', current_revision_id: 3, version: 0 };
  const other = { ...view, ...expected };
  checkComparison(view, view, expected, other);
  for (const change of [{ version: 4 }, { bean: { eligible: false } }]) {
    assert.throws(() => checkComparison(view, { ...view, ...change }, expected, other), /本杯已变化/);
    assert.throws(() => checkComparison(view, view, expected, { ...other, ...change }), /对比杯已变化/);
  }
  assert.throws(() => checkComparison(view, view, undefined, { ...other, source_instance: 'B' }), /来源已变更/);
});

test('dial labels distinguish batch defaults, recorded zero and missing settings', () => {
  assert.equal(dialLabel({ setting: '3.5', inferred_grind: true }), '豆批次默认刻度 3.5');
  assert.equal(dialLabel({ setting: '3.5', inferred_grind: false }), '刻度 3.5');
  assert.equal(dialLabel({ setting: '0' }), '刻度 0');
  assert.equal(dialLabel({ setting: null }), '刻度 —');
});

test('trend explains changes, unknown order and inferred settings', () => {
  const point = { batch: 'B', grinder: 'K6', setting: '3.5', dose_source: 'manual', dose_g: 18 };
  const trend = { points: [point], scope: 'setup', mixed: true };
  assert.match(trendNotes(trend).join(' '), /仅统计.*连续/);
  assert.doesNotMatch(trendNotes({ ...trend, mixed: false }).join(' '), /仅统计/);
  const inferred = { scope: 'recipe', points: [{ ...point, inferred_grind: true }], ambiguous_time: true };
  const text = trendNotes(inferred).join(' ');
  assert.match(text, /豆批次默认刻度/);
  assert.match(text, /时间相同/);
  assert.match(text, /仅展示配方变化/);
});

test('signed differences distinguish missing values, rounded zeros and direction', () => {
  assert.deepEqual([null, -0.001, 0, 0.001, 0.1, -0.1].map(x => signed(x)), ['—', '0', '0', '0', '+0.1', '-0.1']);
  assert.equal(signed(0.001, 4), '+0.001');
});
