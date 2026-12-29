import test from 'node:test';
import assert from 'node:assert/strict';
import {
  curveAxes, dailyScale, difference, linearRange, sampleAt, sampleTime, timeTicks, temperatureRange,
} from '../ui/plot.js';

test('weight and temperature have independent axes with or without pressure', () => {
  const pressure = ['pressure'], weight = ['weight'], group = ['group_temperature'], mix = ['mix_temperature'];
  assert.deepEqual(curveAxes([pressure, weight]), { primary: [pressure], secondary: [weight], lower: [] });
  assert.deepEqual(curveAxes([weight, group]), { primary: [weight], secondary: [group], lower: [] });
  assert.deepEqual(curveAxes([pressure, group]), { primary: [pressure], secondary: [group], lower: [] });
  assert.deepEqual(curveAxes([pressure, weight, group, mix]), {
    primary: [pressure], secondary: [weight], lower: [group, mix],
  });
});

test('linear axes cover the data and put zero on the five-interval grid', () => {
  for (const [min, max] of [[-0.1, 8.9], [-1, 9], [0, 36.2], [-5.1, -0.1], [0, 0], [0.1, 2.1]]) {
    const [low, high] = linearRange(min, max);
    assert.ok(low <= min && high >= max && high > low);
    const zero = -low * 5 / (high - low);
    assert.ok(zero >= 0 && zero <= 5 && Math.abs(zero - Math.round(zero)) < 1e-8);
  }
  assert.deepEqual(linearRange(-0.1, 8.9), [-2.5, 10]);
  assert.deepEqual(linearRange(0, 36.2), [0, 50]);
});

test('difference matches the precision of the reading columns, including zero and missing samples', () => {
  assert.equal(difference(7.66, 6.56), '+1.10');
  assert.equal(difference(0, 0.2), '-0.20');
  assert.equal(difference(0, 0.001), '0.00');
  assert.equal(difference(0.003, 0), '0.00');
  assert.equal(difference(1, null), '—');
  assert.equal(difference(undefined, 1), '—');
});

test('cup ticks are integral, include zero and cover the busiest day', () => {
  assert.deepEqual(dailyScale([0, 2, 7], true), [0, 2, 4, 6, 8]);
  for (const high of [0, 1, 3, 5, 11, 49, 106]) {
    const ticks = dailyScale([high], true);
    assert.equal(ticks[0], 0);
    assert.ok(ticks.length >= 2 && ticks.length <= 6 && ticks.every(Number.isInteger));
    assert.ok(ticks.at(-1) >= high);
  }
});

test('line scales cover flat, narrow and negative series with distinct ticks', () => {
  for (const values of [[0], [92.33, 92.34], [-3.5, 0, 1.9]]) {
    const ticks = dailyScale(values, false);
    assert.ok(ticks[0] < Math.min(...values) && ticks.at(-1) > Math.max(...values));
    assert.ok(ticks.every((value, i) => !i || value > ticks[i - 1]));
  }
  const [low, high] = temperatureRange(91.95, 92.1);
  assert.ok(low < 91.95 && high > 92.1 && high - low <= 1);
});

test('elapsed time shows both endpoints, round interior ticks and room for labels', () => {
  assert.deepEqual(timeTicks(0, 29, 240), [0, 10, 20, 29]);
  for (const [start, end] of [[0, 30.1], [3.27, 8.1], [12.83, 12.94]]) {
    const ticks = timeTicks(start, end, 220);
    assert.equal(ticks[0], start);
    assert.equal(ticks.at(-1), end);
    assert.ok(ticks.every((v, i) => !i || (v - ticks[i - 1]) / (end - start) * 220 >= 45));
  }
});

test('zoomed time labels stay distinct on a wide chart', () => {
  const ticks = timeTicks(10, 10.125, 1500);
  assert.equal(new Set(ticks.map(t => t.toFixed(2))).size, ticks.length);
});

test('read actual nearby samples without crossing gaps or extending the shorter shot', () => {
  const samples = [{time: 0}, {time: 0.2}, {time: 0.4, break_before: true}, {time: 2}];
  assert.equal(sampleAt(samples, 0.16, 0.8), samples[1]);
  assert.equal(sampleAt(samples, 0.2, 0.8), samples[1]);
  assert.equal(sampleAt(samples, 0.21, 0.8), null);
  assert.equal(sampleAt(samples, 0.4, 0.8), samples[2]);
  assert.equal(sampleAt(samples, 1.94, 0.8), null);
  assert.equal(sampleAt(samples, 2.01, 0.8), null);
  assert.equal(sampleAt([], 0, 0.8), null);
});

test('cursor snaps to the closest real timestamp across two independent sample clocks', () => {
  const current = { time: 1.2 };
  const reference = { time: 1.31 };
  assert.equal(sampleTime(1.22, current, reference), 1.2);
  assert.equal(sampleTime(1.31, current, reference), 1.31);
  assert.equal(sampleTime(1.24, current, null), 1.2);
  assert.equal(sampleTime(1.29, null, reference), 1.31);
  assert.equal(sampleTime(1.25, null, null), 1.25);
});

test('a zoomed cursor only snaps to visible samples and still respects recording gaps', () => {
  const samples = [{ time: 0 }, { time: 0.2 }, { time: 0.4 }, { time: 0.6, break_before: true }];
  assert.equal(sampleAt(samples, 0.05, 0.8, 0.05, 0.32), samples[1]);
  assert.equal(sampleAt(samples, 0.35, 0.8, 0.05, 0.35), samples[1]);
  assert.equal(sampleAt(samples, 0.25, 0.8, 0.23, 0.35), null);
  assert.equal(sampleAt(samples, 0.45, 0.8, 0.45, 0.6), null);
});
