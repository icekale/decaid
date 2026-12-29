function tickStep(minimum, multiples = [1, 2, 5, 10]) {
  const base = 10 ** Math.floor(Math.log10(minimum));
  return multiples.find(n => n * base >= minimum) * base;
}

export function dailyScale(values, columns) {
  const high = Math.max(...values);
  const low = columns ? 0 : Math.min(...values);
  const padding = columns ? 0 : Math.max(0.02, (high - low) * 0.08);
  const step = tickStep(Math.max(columns ? 1 : 0.01, (high - low + 2 * padding) / 5));
  const first = Math.floor((low - padding) / step);
  const last = Math.max(first + 1, Math.ceil((high + padding) / step));
  return Array.from({ length: last - first + 1 }, (_, i) => +((first + i) * step).toFixed(2));
}

export function curveAxes(channels) {
  const primary = channels.filter(([key]) => key !== 'weight' && !key.endsWith('temperature'));
  const weight = channels.filter(([key]) => key === 'weight');
  const temperatures = channels.filter(([key]) => key.endsWith('temperature'));
  if (!temperatures.length) return { primary, secondary: weight, lower: [] };
  if (!primary.length) return { primary: weight, secondary: temperatures, lower: [] };
  if (!weight.length) return { primary, secondary: temperatures, lower: [] };
  return { primary, secondary: weight, lower: temperatures };
}

export function linearRange(min, max) {
  const bottom = Math.min(0, min);
  const span = Math.max(0, max) - bottom;
  const multiples = [1, 2, 2.5, 5, 10];
  let step = tickStep(Math.max(0.1, span / 5), multiples);
  if (Math.floor(bottom / step) + 5 < Math.ceil(max / step)) {
    step = tickStep(span / 4, multiples);
  }
  const first = Math.floor(bottom / step);
  return [first * step, (first + 5) * step];
}

export function temperatureRange(min, max) {
  const step = tickStep(Math.max(0.1, (max - min) / 4));
  const low = Math.floor(((min + max) / 2) / step - 2) * step;
  return [low, low + 5 * step];
}

export function timeTicks(start, end, width) {
  const spacing = Math.max(0.01, (end - start) * 52 / width);
  const step = tickStep(spacing);
  const ticks = [start];
  for (let i = Math.ceil((start + spacing) / step); i * step <= end - spacing; i++) {
    ticks.push(i * step);
  }
  ticks.push(end);
  return ticks;
}

export function difference(value, reference) {
  if (value == null || reference == null) return '—';
  const delta = (value - reference).toFixed(2);
  if (Number(delta) === 0) return '0.00';
  return Number(delta) > 0 ? '+' + delta : delta;
}

export function sampleAt(points, time, gapLimit, start = -Infinity, end = Infinity) {
  if (time < start || time > end) return null;
  const index = points.findIndex(p => p.time >= time);
  if (index < 0) return null;
  const after = points[index];
  if (after.time === time) return after;
  const before = points[index - 1];
  if (!before || after.break_before || after.time - before.time > gapLimit) return null;
  if (before.time < start) return after.time <= end ? after : null;
  if (after.time > end) return before;
  return time - before.time <= after.time - time ? before : after;
}

export function sampleTime(time, current, other) {
  if (!current) return other?.time ?? time;
  if (!other || Math.abs(current.time - time) <= Math.abs(other.time - time)) return current.time;
  return other.time;
}
