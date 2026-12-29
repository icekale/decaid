import test from 'node:test';
import assert from 'node:assert/strict';
import { parseDeepLink } from '../ui/deeplink.js';
import { gapRows, statusLabel, tuningText, validationText } from '../ui/learning.js';

test('deep link keeps source and shot exact and defaults to the quick rating view', () => {
  assert.deepEqual(parseDeepLink('#source=decaid-local-1a2b&shot=c%2Fd%20e%26f%23g&view=taste'),
    { source: 'decaid-local-1a2b', shot: 'c/d e&f#g', view: 'taste' });
  assert.deepEqual(parseDeepLink('#source=s&shot=1&view=report'), { source: 's', shot: '1', view: 'report' });
  assert.deepEqual(parseDeepLink('#source=s&shot=1&view=other'), { source: 's', shot: '1', view: 'taste' });
});

test('deep link ignores fragments without both source and shot', () => {
  assert.equal(parseDeepLink(''), null);
  assert.equal(parseDeepLink('#shot=1'), null);
  assert.equal(parseDeepLink('#source=s'), null);
  assert.equal(parseDeepLink(undefined), null);
});

test('learning status and validation copy follow the server states', () => {
  assert.equal(statusLabel('ready'), '已通过门槛');
  assert.equal(statusLabel('collecting'), '收集评分');
  assert.equal(statusLabel('distant'), '相似萃取不足');
  assert.equal(statusLabel('incomplete'), '本杯数据不足');
  assert.equal(validationText(null), '尚未进入历史验证');
  const validation = validationText({ count: 20, minimum: 20, wins: 18, mae: 0, median_mae: 2.5 });
  assert.match(validation, /20.*18/);
  assert.match(validation, /平均绝对误差 0 分.*中位数基线 2.5 分/);
  assert.match(validationText({ count: 0, minimum: 20, wins: 0 }), /萃取顺序/);
});

test('tuning copy states the gate and the comparable group counts', () => {
  const text = tuningText({ min_group: 5, median_gain: 1, alpha: 0.05, groups: 3, groups_with_minimum: 1 });
  assert.match(text, /至少 5 杯/);
  assert.match(text, /3 组.*1 组满 5 杯/);
  assert.match(text, /时间.*重叠/);
});

function row(overrides) {
  return { eligible: true, rating: null, batch: 'spring', grinder: 'K6', setting: '3.4', local_time: '2026-01-02T08:00:00+08:00',
    dose_source: 'manual', yield_g: 36, target_yield: 36, ...overrides };
}

test('gap predicates count only eligible shots and treat target-equal doses as unmeasured', () => {
  const rows = [
    row({ rating: 7 }),
    row({ rating: null }),
    row({ batch: '' }),
    row({ dose_source: 'target' }),
    row({ dose_source: 'annotation' }),
    row({ dose_source: null }),
    row({ yield_g: 36, target_yield: 36 }),
    row({ yield_g: null }),
    row({ local_time: null }),
    row({ eligible: false, rating: null }),
  ];
  const predicates = Object.fromEntries(gapRows({}).map(item => [item.key, item.predicate]));
  const hits = key => rows.filter(predicates[key]).length;
  assert.equal(hits('unrated_eligible'), 8);
  assert.equal(hits('missing_batch'), 1);
  assert.equal(hits('missing_measured_dose'), 2);
  assert.equal(hits('missing_measured_yield'), 1);
  assert.equal(hits('no_offset_time'), 1);
});

test('gap counts come from the server payload and default to zero', () => {
  const rows = gapRows({ unrated_eligible: 4, missing_measured_yield: 0 });
  assert.deepEqual(rows.map(item => [item.key, item.count]).slice(0, 2), [['unrated_eligible', 4], ['missing_batch', 0]]);
  assert.equal(rows.find(item => item.key === 'missing_measured_yield').count, 0);
});

test('source confirmation opens only the matching shots, and stale reviews have their own queue', () => {
  const rows = [row({ source_shot_id: '1' }), row({ source_shot_id: '2' }),
    row({ source_shot_id: '3', state: 'stale', eligible: false })];
  const gaps = gapRows({ source_enjoyment_unconfirmed: 1, stale: 1 }, ['2']);
  const matches = key => rows.filter(gaps.find(gap => gap.key === key).predicate).map(item => item.source_shot_id);
  assert.deepEqual(matches('source_enjoyment_unconfirmed'), ['2']);
  assert.deepEqual(matches('stale'), ['3']);
});
