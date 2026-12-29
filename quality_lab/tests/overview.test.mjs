import test from 'node:test';
import assert from 'node:assert/strict';
import { calendarStatus, inWindow, daily, dailyValue, priorities, stability } from '../ui/overview.js';

const today = '2026-01-02';
const items = [0, 1, 6, 7, 29, 30, 89, 90, -1, null].map((days, index) => ({
  day: days === null ? null : new Date(Date.parse(today) - days * 86400000).toISOString().slice(0, 10),
  source_shot_id: String(index), eligible: true, rating: index ? null : 0, duration_seconds: index + 20,
  recipe: 'espresso', grinder: 'mill', batch: 'bag', setting: '2', flags: [],
}));

test('inclusive time windows, records without a local date, zero and missing ratings', () => {
  const calendar = calendarStatus({ items, today, timezone: 'Asia/Shanghai' });
  assert.match(calendar, /1 杯时间不确定/);
  assert.match(calendar, /1 杯日期晚于今天/);
  assert.deepEqual([1, 7, 30, 90, 0].map(n => inWindow(items, today, n).length), [1, 3, 5, 7, 10]);
  const days = daily(inWindow(items, today, 7), 'rating', today, 7);
  assert.equal(days.length, 7);
  assert.equal(days.at(-1).value, 0);
  assert.equal(days.at(-2).value, null);
  assert.equal(days.at(-2).rows.length, 0);
  assert.equal(daily([], 'count', today, 1)[0].value, 0);
  assert.equal(daily(items, 'count', today, 0).reduce((n, d) => n + d.value, 0), 9);
});

test('duration spread uses the same known batch, recipe and grinder', () => {
  assert.equal(stability(items.slice(0, 4))[0].spread, null);
  const rows = [...items.slice(0, 5), { ...items[0], batch: null }, { ...items[0], grinder: null },
    { ...items[0], recipe: 'ristretto' }, { ...items[0], eligible: false }];
  const groups = stability(rows);
  assert.deepEqual(groups.map(group => group.rows.length), [5, 1]);
  assert.equal(groups[0].spread, 1);
});

test('priority queue preserves unrated records and surfaces unexplored settings and deviations', () => {
  const chosen = priorities([items[0], items[1], items[2], { ...items[3], attention: true },
    { ...items[4], setting: '3' }, { ...items[5], eligible: false }]);
  assert.deepEqual(new Set(chosen.map(x => x.row.source_shot_id)), new Set(['1','2','3','4']));
  assert.ok(chosen.findIndex(x => x.row.attention) < chosen.findIndex(x => x.row === items[2]));
});

test('daily readouts preserve zero, missing values, units and brew ratios', () => {
  assert.equal(dailyValue('count', 4), '4 杯');
  assert.equal(dailyValue('rating', 0), '0 分');
  assert.equal(dailyValue('rating', null), '—');
  assert.equal(dailyValue('ratio', null), '—');
  assert.equal(dailyValue('ratio', 2.063), '1∶2.06');
  assert.equal(dailyValue('spread', 0.261), '0.26 s');
});

test('daily consumption sums known doses and keeps missing days blank', () => {
  const entries = [17, 18, null].map(dose_g => ({ ...items[0], dose_g }));
  const days = daily(entries, 'dose_g', today, 7);
  assert.equal(days.at(-1).value, 35);
  assert.equal(days.at(-1).rows.length, 2);
  assert.equal(days.at(-2).value, null);
});

test('stability uses the last ten extractions through the selected day and requires five', () => {
  const entries = Array.from({ length: 12 }, (_, i) => ({ ...items[0],
    day: new Date(Date.parse(today) - i * 86400000).toISOString().slice(0, 10), duration_seconds: 20 + i }));
  const days = daily(entries, 'spread', today, 30);
  assert.equal(days.at(-1).value, 2.5);
  assert.equal(days.at(-1).rows.length, 10);
  assert.equal(days.at(-9).value, null);
  assert.equal(days.at(-8).value, 1);
  const [group] = stability(entries);
  assert.deepEqual(group.rows, days.at(-1).rows);
  assert.equal(group.center, 24.5);
  assert.equal(group.spread, days.at(-1).value);
});


test('the shot header converts instants across local midnight without moving floating times', async () => {
  const { date } = await import('../ui/findings.js');
  assert.equal(date('2026-01-01T16:00:00Z', 'Asia/Shanghai'), '2026-01-02 00:00');
  assert.equal(date('2026-01-01T16:00:00Z', 'UTC'), '2026-01-01 16:00');
  assert.equal(date('2026-01-01T16:00:00', 'Asia/Shanghai'), '2026-01-01 16:00');
});
