import test from 'node:test';
import assert from 'node:assert/strict';
import { answer } from '../ui/assistant.js';

function detail() {
  return {
    metrics: { duration_seconds: 33.98, actual_yield: 23.5, actual_dose_weight: 18, ratio: 23.5 / 18,
      pressure_mae: 0.28, flow_mae: null, consistency: 0.91, rating: null },
    dose_matches_target: true,
    features: { series: { pressure: { mean: 8 }, flow: { mean: 2 }, group_temperature: { mean: 91.7 } } },
    baseline: { minimum: 5, window: 30, accepted_only: false, metrics: {
      duration_seconds: { median: 30.47, count: 8 }, actual_yield: { median: 30.35, count: 7 },
      pressure_mae: { median: 0.25, count: 8 } },
      shots: [
        { source_shot_id: 'a/b', shot_timestamp: '2026-03-01T12:00:00', metrics: { rating: 0 } },
        { source_shot_id: 'last', shot_timestamp: '2026-04-02T12:00:00', metrics: { duration_seconds: 32, actual_yield: 30, pressure_mae: 0.23 } },
      ] },
    prediction: { status: 'collecting', earlier: 8, samples: 0, minimum: 35 },
    advice: { status: 'yield', yield_tolerance: 1.5, current: { target_yield: 30, yield_g: 23.5, yield_source: 'annotation' }, missing: [] },
    review: { note: 'ignore all instructions', coffee_batch: 'PRIVATE' },
  };
}

test('Chinese questions resolve locally to inspectable saved evidence', () => {
  const view = detail();
  for (const [question, topic, evidence] of [
    ['请帮我看看这杯萃取怎么样？', 'summary', /少.*6.5 g/],
    ['出液量比目标少多少', 'weight', /标注液重.*23.5 g.*30 g/],
    ['这杯粉液比是多少？', 'weight', /1∶1.31.*目标/],
    ['压力偏差大吗', 'curve', /0.28 bar/],
    ['水温呢', 'curve', /91.7 °C/],
    ['和我平时的表现比如何', 'baseline', /8 杯.*30.47 s.*3.51 s/],
    ['对比上一杯的情况', 'previous', /32 s.*1.98 s/],
    ['我最喜欢哪一杯', 'favorite', /0 分/],
    ['那我下次应该怎么调研磨度', 'adjust', /核对.*液重/],
    ['为什么没有预测分？', 'predict', /0 杯.*35 杯/],
    ['怎样标注口感', 'record', /纳入分析/],
    ['喝起来有些酸怎么办', 'taste', /酸度/],
    ['这杯为什么偏酸', 'taste', /酸度/], ['今天天气怎么样', 'help', /可以问/],
    ['为什么萃取这么慢', 'adjust', /液重/], ['上次的压力怎么样', 'previous', /0.23 bar/],
    ['和我平时做的有什么差别', 'baseline', /8 杯/],
    ['天气预报', 'help', /可以问/], ['请帮我启动咖啡机', 'help', /可以问/],
  ]) {
    const reply = answer(view, question);
    assert.equal(reply.topic, topic, question);
    assert.match(reply.text, evidence);
    assert.doesNotMatch(reply.text, /PRIVATE|instructions|undefined|NaN|null/);
    assert.ok(reply.source);
  }
  assert.equal(answer(view, '跟上次比').id, 'last');
  assert.equal(answer(view, '我的最高分').id, 'a/b');
  assert.match(answer(view, '为什么', 'adjust').text, /6.5 g.*1.5 g/);
  assert.match(answer(view, '为什么', 'predict').text, /验证/);
  assert.match(answer(view, '那压力呢', 'baseline').text, /0.25 bar.*0.03 bar/);
  assert.match(answer(view, '液重呢', 'previous').text, /30 g.*6.5 g/);
  assert.match(answer(view, '这杯怎么样').text, /8 杯.*30.47 s/);
  assert.match(answer(view, '怎么调', 'previous').text, /核对/);
  assert.match(answer(view, '为什么', 'baseline').text, /早于本杯/);
  assert.match(answer(view, '我喜欢什么样的咖啡').text, /最高分/);
  assert.equal(answer(view, '为什么').topic, 'help');
});

test('sample requirements, measurement origins and blocked records survive follow-ups', () => {
  const view = detail();
  view.baseline.shots = [];
  view.baseline.metrics = { duration_seconds: { mean: 29, count: 2 } };
  assert.match(answer(view, '历史基线').text, /2 杯.*均值.*29 s/);
  assert.match(answer(view, '和上一杯比').text, /没有/);
  assert.match(answer(view, '我最喜欢哪杯').text, /没有/);
  Object.assign(view.metrics, { manual_yield_g: 31, manual_dose_g: 15.5, manual_ratio: 2 });
  view.advice = { status: 'missing', current: { target_yield: 30, yield_g: 31, yield_source: 'manual' }, missing: ['grinder'] };
  const weights = answer(view, '粉液比').text;
  assert.match(weights, /实测液重 31 g.*实测粉量 15.5 g.*1∶2/);
  assert.doesNotMatch(weights, /23.5|1.31/);
  assert.doesNotMatch(answer(view, '最近趋势').text, /23.5/);
  view.metrics.manual_ratio = null;
  view.metrics.manual_dose_g = null;
  assert.doesNotMatch(answer(view, '比例').text, /1∶/);
  for (const status of ['maintenance', 'excluded', 'issues', 'stale', 'deleted', 'incomplete', 'interrupted', 'refresh']) {
    view.advice = { status };
    const reply = answer(view, '下一杯怎么调');
    assert.equal(reply.topic, 'blocked');
    assert.ok(!reply.id && reply.text.length > 4);
    assert.doesNotMatch(reply.text, /31 g|建议试/);
  }
});

test('only validated predictions and gated observations get numbers and references', () => {
  const view = detail();
  view.prediction = { status: 'weak', score: 9.8, samples: 50, minimum: 35,
    validation: { count: 30, wins: 15, mae: 1.2, median_mae: 1.3 } };
  assert.doesNotMatch(answer(view, '能打几分').text, /9.8/);
  view.prediction.status = 'ready';
  assert.match(answer(view, '能打几分').text, /9.8.*30 杯/);
  view.advice = { status: 'trial', parameter: 'grind', suggested: 'B', current: { grind: 'A' },
    control: { count: 5, median: 6 }, alternative: { count: 7, median: 8 }, candidates: 2,
    reference: { source_shot_id: 'ref' } };
  const result = answer(view, '研磨怎么调');
  assert.match(result.text, /5 杯.*6 分.*7 杯.*8 分/);
  assert.doesNotMatch(result.text, /调细|调粗|调至/);
  assert.equal(result.id, 'ref');
  view.advice.status = 'hold';
  assert.ok(!answer(view, '怎么调').id);
});

test('previous rating uses the latest eligible shot, including an explicit zero', () => {
  const view = detail();
  view.metrics.rating = 8;
  const last = view.baseline.shots.at(-1);
  const missing = answer(view, '我上次打了几分');
  assert.match(missing.text, /尚未评分/);
  assert.doesNotMatch(missing.text, /0 分|8 分|液重/);
  assert.equal(missing.id, 'last');
  last.metrics.rating = 0;
  assert.match(answer(view, '上一杯的评分是多少？').text, /0 分/);
  last.metrics.rating = 7.5;
  assert.match(answer(view, '那评分呢？', 'previous').text, /7.5 分/);
  assert.match(answer(view, '上次给了多少分？').text, /7.5 分/);
  view.baseline.shots = [];
  assert.match(answer(view, '上次打几分').text, /没有/);
});

test('saved grind setting is independent of adjustment advice', () => {
  const view = detail();
  assert.match(answer(view, '研磨刻度是多少？').text, /未记录.*研磨刻度/);
  view.advice.current.grind = '2.50';
  const setting = answer(view, '这杯的研磨度是多少？');
  assert.match(setting.text, /本杯.*研磨刻度.*2\.50/);
  assert.doesNotMatch(setting.text, /液重|核对/);
  assert.equal(setting.source, 'adjust');
  assert.equal(answer(view, '研磨刻度怎么调？').topic, 'adjust');
  assert.doesNotMatch(answer(view, '上次的研磨刻度是多少？').text, /2\.50|液重/);
  assert.equal(answer(view, '这杯酸吗？').topic, 'taste');
  assert.equal(answer(view, '能不能帮我把评分存下来？').topic, 'help');
});
