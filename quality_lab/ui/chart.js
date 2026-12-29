import { curveAxes, difference, linearRange, sampleAt, sampleTime, temperatureRange, timeTicks } from './plot.js';
import { fmt } from './findings.js';

const find = selector => document.querySelector(selector);
const canvas = find('#plot canvas');
const ctx = canvas.getContext('2d');
const table = find('#readings');
const series = [
  ['pressure', '压力', 'bar', '#04775f'],
  ['flow', '流量', 'mL/s', '#2569d0'],
  ['weight', '重量', 'g', '#c56c15'],
  ['resistance', '粉饼阻力', 'bar·s/mL', '#784dae'],
  ['weight_flow', '重量流速', 'g/s', '#b43a87'],
  ['group_temperature', '冲煮头', '°C', '#d95250'],
  ['mix_temperature', '混水温度', '°C', '#a76646'],
];
const active = new Set(['pressure', 'flow', 'weight']);
let visible = [];
let axes;
const phases = { preinfusion: '预浸泡', pouring: '萃取' };
let points = [];
let reference = [];
let envelope = [];
let markers = [];
let selectedEvent;
let sampleTimes = [];
let referenceGap, duration;
let start, end, width, height, cursor, anchor, drag, gapLimit;
const left = 38;
const panelGap = 38;
const right = () => width - 38;
const x = time => left + (time - start) / (end - start) * (right() - left);
const clamp = (n, min, max) => Math.max(min, Math.min(n, max));
const phaseName = point => phases[point?.phase] || '';
const gap = (index, data = points) => index > 0 && (data[index].break_before ||
  data[index].time - data[index - 1].time > (data === points ? gapLimit : referenceGap));

function available(key) {
  return points.some(p => p[key] != null || (!reference.length && p['target_' + key] != null))
    || reference.some(p => p[key] != null);
}

function reset() {
  selectedEvent = null;
  start = 0;
  end = duration;
  anchor = drag = cursor = null;
  draw();
}

export function focusInterval(event, channels = []) {
  for (const key of channels) {
    if (available(key)) active.add(key);
  }
  if (channels.length) updateLegend();
  selectedEvent = event;
  start = Math.max(0, event.start - 2);
  end = Math.min(duration, event.end + 2);
  anchor = drag = cursor = null;
  draw();
  find('#plot').scrollIntoView({ block: 'center' });
}

function withResistance(curve) {
  return curve.map(p => p.phase === 'pouring' && p.pressure > 2 && p.pressure <= 16 && p.flow > 0.5 && p.flow <= 15
    ? { ...p, resistance: p.pressure / p.flow } : p);
}

function updateLegend() {
  const buttons = find('#legend').children;
  visible = series.filter(([key], i) => active.has(key) && !buttons[i].disabled);
  axes = curveAxes(visible);
  canvas.classList.toggle('split', axes.lower.length > 0);
  const compare = reference.length > 0 || visible.some(([key]) => points.some(p => p['target_' + key] != null));
  table.classList.toggle('single', !compare);
  const name = find('#otherName').textContent;
  const note = compare ? ['差值 = 本杯 − ' + name + '（虚线）'] : [];
  if (envelope.length) note.push('色带为收藏的 10%–90% 区间');
  find('#lineKey').textContent = note.join(' · ');
  const rows = table.tBodies[0];
  rows.replaceChildren();
  for (const [i, [key, label, unit, color]] of series.entries()) {
    const button = buttons[i];
    const selected = visible.some(([channel]) => key === channel);
    const last = selected && visible.length === 1;
    button.setAttribute('aria-pressed', selected);
    button.setAttribute('aria-disabled', button.disabled || last);
    button.title = last ? '至少保留一条曲线' : label + ' · ' + unit;
    if (!selected) continue;
    const row = rows.insertRow();
    const header = document.createElement('th');
    header.scope = 'row';
    header.style.setProperty('--ink', color);
    const suffix = document.createElement('small');
    suffix.textContent = unit;
    header.append(label, ' ', suffix);
    row.append(header);
    row.insertCell();
    row.insertCell();
    row.insertCell();
  }
}

function readSample({ current, other, time }) {
  const separateTimes = reference.length > 0;
  const stamp = separateTimes && (current || other) ? '就近采样' : fmt(time, ' s', 2);
  const phase = current || other ? phaseName(current) : '采样间断';
  find('#sampleTime').textContent = [stamp, phase].filter(Boolean).join(' · ');
  find('#currentTime').textContent = separateTimes ? fmt(current?.time, ' s', 3) : '';
  find('#otherTime').textContent = separateTimes ? fmt(other?.time, ' s', 3) : '';
  visible.forEach(([key], i) => {
    const value = current?.[key];
    const target = reference.length ? other?.[key] : current?.['target_' + key];
    const cells = table.tBodies[0].rows[i].cells;
    cells[1].textContent = value?.toFixed(2) ?? '—';
    cells[2].textContent = target?.toFixed(2) ?? '—';
    cells[3].textContent = difference(value, target);
  });
}

export function showCurve(view, other, band = [], referenceName = '对比杯') {
  points = withResistance(view.curve);
  markers = other ? [] : view.diagnostics.events;
  envelope = band;
  const skipped = view.curve_skipped;
  gapLimit = Math.max(0.8, 3 * view.features.sample_interval_stats.median);
  reference = withResistance(other?.curve || []);
  referenceGap = other && Math.max(0.8, 3 * other.features.sample_interval_stats.median);
  duration = Math.max(points.at(-1)?.time || 0, reference.at(-1)?.time || 0);
  sampleTimes = [...new Set([...points, ...reference].map(p => p.time))].sort((a, b) => a - b);
  const channels = series.filter(([key]) => available(key));
  const empty = !channels.length || !points.length || (other && !reference.length);
  if (channels.length && !channels.some(([key]) => active.has(key))) active.add(channels[0][0]);
  find('#otherName').textContent = other ? referenceName : '目标';
  find('#noCurve').hidden = !empty;
  for (const el of [find('#plot'), find('#legend'), find('#chartFoot'), find('.chart .pair')]) {
    el.hidden = empty;
  }
  find('#legend').replaceChildren();
  for (const [key, name, , color] of series) {
    const button = document.createElement('button');
    button.textContent = name;
    button.style.setProperty('--ink', color);
    button.disabled = !channels.some(([channel]) => channel === key);
    button.onclick = () => {
      if (button.getAttribute('aria-disabled') === 'true') return;
      if (active.has(key)) active.delete(key);
      else active.add(key);
      updateLegend();
      draw();
    };
    find('#legend').append(button);
  }
  updateLegend();
  const gaps = points.filter((_, i) => gap(i)).length + reference.filter((_, i) => gap(i, reference)).length;
  const dropped = [...Object.values(skipped), ...Object.values(other?.curve_skipped || {})].reduce((total, n) => total + n, 0);
  find('#gaps').textContent = [gaps && gaps + ' 处采样间断', dropped && '跳过 ' + dropped + ' 帧'].filter(Boolean).join(' · ');
  find('#noCurve').textContent = skipped.mixed_time_bases ? '时间戳混用本地时间与时区偏移，无法对齐曲线。' : '有效采样点不足，无法绘制曲线。';
  if (other && empty) find('#noCurve').textContent = (points.length ? '对比杯' : '本杯') + '缺少有效曲线，可查看下方指标。';
  reset();
}

function line(x1, y1, x2, y2, color) {
  ctx.strokeStyle = color;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(x1, y1);
  ctx.lineTo(x2, y2);
  ctx.stroke();
}

function drawPhases(top, bottom) {
  for (let i = 0; i < points.length - 1;) {
    const point = points[i];
    let j = i + 1;
    while (j < points.length - 1 && points[j].phase === point.phase) j++;
    const a = Math.max(left, x(point.time));
    const b = Math.min(right(), x(points[j].time));
    if (a < b && point.phase) {
      ctx.fillStyle = point.phase === 'preinfusion' ? '#f9f3e9' : '#f2f8f5';
      ctx.fillRect(a, top, b - a, bottom - top);
      if (b - a > 44) {
        ctx.fillStyle = '#657771';
        ctx.textAlign = 'center';
        ctx.fillText(phaseName(point), (a + b) / 2, top - 12);
      }
    }
    i = j;
  }
  for (let i = 1; i < points.length; i++) {
    if (!gap(i)) continue;
    const a = clamp(x(points[i - 1].time), left, right());
    const b = clamp(x(points[i].time), left, right());
    ctx.fillStyle = '#f7dbd1';
    ctx.fillRect(a, top, b - a, bottom - top);
  }
  for (const event of markers) {
    if (event.end < start || event.start > end || (event !== selectedEvent && event.end - event.start >= duration * 0.9)) continue;
    const a = clamp(x(event.start), left, right());
    const b = clamp(x(event.end), left, right());
    ctx.fillStyle = event === selectedEvent ? '#ce771e38' : '#e9943620';
    ctx.fillRect(a, top, Math.max(2, b - a), bottom - top);
    ctx.fillStyle = '#c67323';
    ctx.fillRect(a, top, Math.max(2, b - a), 3);
  }
}

function axis(channels, secondary, top, bottom) {
  if (!channels.length) return;
  const temperature = channels.every(([key]) => key.endsWith('temperature'));
  let min = Infinity, max = -Infinity;
  function include(value) {
    if (value == null) return;
    min = Math.min(min, value);
    max = Math.max(max, value);
  }
  for (const [key] of channels) {
    for (const point of points) {
      include(point[key]);
      if (!reference.length) include(point['target_' + key]);
    }
    for (const point of reference) include(point[key]);
    for (const point of envelope) {
      include(point[key]?.[0]);
      include(point[key]?.[1]);
    }
  }
  const [low, high] = temperature ? temperatureRange(min, max) : linearRange(min, max);
  const y = value => bottom - (value - low) / (high - low) * (bottom - top);
  ctx.fillStyle = '#60736c';
  ctx.textAlign = secondary ? 'left' : 'right';
  for (let i = 0; i <= 5; i++) {
    const value = low + i * ((high - low) / 5);
    ctx.fillText(fmt(value, '', 2), secondary ? right() + 6 : left - 6, y(value) + 4, 31);
  }
  ctx.textAlign = secondary ? 'right' : 'left';
  const units = [...new Set(channels.map(item => item[2]))];
  const unitY = channels === axes.lower ? top - panelGap / 2 + 4 : top - 25;
  ctx.fillText(units.join(' · '), secondary ? width - 1 : 1, unitY, width - 56);
  ctx.save();
  ctx.beginPath();
  ctx.rect(left - 1, top - 2, right() - left + 2, bottom - top + 4);
  ctx.clip();
  for (const [key, , , color] of channels) {
    ctx.fillStyle = color + '30';
    for (let i = 1; i < envelope.length; i++) {
      const a = envelope[i - 1], b = envelope[i];
      if (!a[key] || !b[key]) continue;
      ctx.beginPath();
      ctx.moveTo(x(a.time), y(a[key][0]));
      ctx.lineTo(x(b.time), y(b[key][0]));
      ctx.lineTo(x(b.time), y(b[key][1]));
      ctx.lineTo(x(a.time), y(a[key][1]));
      ctx.fill();
    }
    ctx.strokeStyle = color;
    ctx.lineJoin = 'round';
    const overlay = reference.length ? [reference, key] : [points, 'target_' + key];
    for (const [data, field] of [[points, key], overlay]) {
      const actual = data === points && field === key;
      ctx.setLineDash(actual ? [] : [5, 4]);
      ctx.lineWidth = actual ? 2.4 : 1.6;
      ctx.globalAlpha = actual ? 1 : 0.72;
      ctx.beginPath();
      let connect = false;
      data.forEach((p, i) => {
        const value = p[field];
        if (value == null) {
          connect = false;
          return;
        }
        if (connect && !gap(i, data)) ctx.lineTo(x(p.time), y(value));
        else {
          ctx.moveTo(x(p.time), y(value));
          if (i + 1 === data.length || gap(i + 1, data) || data[i + 1][field] == null) {
            ctx.lineTo(x(p.time) + 2, y(value));
          }
        }
        connect = true;
      });
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
    ctx.setLineDash([]);
    for (const [point, field] of [[cursor?.current, key], reference.length ? [cursor?.other, key] : [cursor?.current, 'target_' + key]]) {
      if (point?.[field] == null || drag != null) continue;
      const actual = point === cursor.current && field === key;
      ctx.beginPath();
      ctx.arc(x(point.time), y(point[field]), actual ? 4.5 : 3.3, 0, Math.PI * 2);
      ctx.fillStyle = actual ? color : 'white';
      ctx.fill();
      ctx.strokeStyle = actual ? 'white' : color;
      ctx.lineWidth = 1.6;
      ctx.stroke();
    }
  }
  ctx.restore();
}

function grid(top, bottom) {
  for (let i = 0; i <= 5; i++) {
    const row = top + i * (bottom - top) / 5;
    line(left, row, right(), row, '#dce6e0');
  }
}

function draw() {
  width = canvas.clientWidth;
  height = canvas.clientHeight;
  if (!points.length || width <= left * 2 || end <= start) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  ctx.scale(scale, scale);
  ctx.font = '12px Inter, system-ui, sans-serif';
  const top = 37, bottom = height - 30;
  const lowerTop = bottom - 100;
  const upperBottom = axes.lower.length ? lowerTop - panelGap : bottom;
  drawPhases(top, bottom);
  grid(top, upperBottom);
  if (axes.lower.length) grid(lowerTop, bottom);
  for (const time of timeTicks(start, end, right() - left)) {
    const col = x(time);
    line(col, top, col, bottom, '#e3ebe6');
    ctx.textAlign = 'center';
    ctx.fillStyle = '#60736c';
    ctx.fillText(fmt(time, 's', 2), col, bottom + 20);
  }
  if (cursor && drag == null) {
    const col = x(cursor.time);
    line(col, top, col, bottom, '#426f64');
  }
  axis(axes.primary, false, top, upperBottom);
  axis(axes.secondary, true, top, upperBottom);
  axis(axes.lower, true, lowerTop, bottom);
  find('#zoomOut').disabled = find('#resetZoom').disabled = start === 0 && end === duration;
  find('#zoomIn').disabled = end - start < 0.25;
  if (drag != null) {
    ctx.fillStyle = '#196a5130';
    ctx.fillRect(x(anchor), top, x(drag) - x(anchor), bottom - top);
  }
  const commonEnd = Math.min(end, points.at(-1).time, reference.at(-1)?.time ?? end);
  readSample(cursor ?? reading(commonEnd >= start ? commonEnd : end));
}

function zoom(factor) {
  const range = Math.min((end - start) * factor, duration);
  start = clamp((start + end - range) / 2, 0, duration - range);
  end = start + range;
  cursor = null;
  draw();
}

find('#zoomIn').onclick = () => zoom(0.5);
find('#zoomOut').onclick = () => zoom(2);
find('#resetZoom').onclick = canvas.ondblclick = reset;
function reading(time) {
  const current = sampleAt(points, time, gapLimit, start, end);
  const other = sampleAt(reference, time, referenceGap, start, end);
  return { time: sampleTime(time, current, other), current, other };
}

function inspect(event) {
  const col = event.clientX - canvas.getBoundingClientRect().left;
  const time = start + clamp((col - left) / (right() - left), 0, 1) * (end - start);
  cursor = reading(time);
  if (anchor != null && Math.abs(x(anchor) - col) > 7) drag = time;
  draw();
  return time;
}
canvas.onpointermove = inspect;
canvas.onpointerdown = event => {
  if (!points.length) return;
  canvas.setPointerCapture(event.pointerId);
  anchor = inspect(event);
};
canvas.onpointerup = () => {
  if (drag != null && Math.abs(drag - anchor) >= 0.1) {
    start = Math.min(anchor, drag);
    end = Math.max(anchor, drag);
    cursor = null;
  }
  anchor = drag = null;
  draw();
};
function clearCursor() {
  anchor = drag = cursor = null;
  draw();
}
canvas.onpointercancel = canvas.onblur = clearCursor;
canvas.onpointerleave = event => {
  if (event.pointerType === 'mouse' && anchor == null) clearCursor();
};
canvas.onkeydown = event => {
  if (event.key === 'Escape') return clearCursor();
  if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
  event.preventDefault();
  const inside = sampleTimes.filter(time => time >= start && time <= end);
  if (!inside.length) return;
  const time = event.key === 'ArrowRight'
    ? inside.find(t => !cursor || t > cursor.time) ?? inside.at(-1)
    : inside.findLast(t => !cursor || t < cursor.time) ?? inside[0];
  cursor = reading(time);
  draw();
};
new ResizeObserver(draw).observe(canvas);
