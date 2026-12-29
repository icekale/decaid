const find = selector => document.querySelector(selector);
const canvas = find('#plot canvas');
const ctx = canvas.getContext('2d');
const tooltip = find('#tooltip');
const series = [
  ['pressure', '压力', 'bar', '#008568'],
  ['flow', '流量', 'mL/s', '#3976d4'],
  ['resistance', '粉饼阻力', 'bar·s/mL', '#784dae'],
  ['weight', '重量', 'g', '#c47927'],
  ['weight_flow', '重量流速', 'g/s', '#9d55b1'],
  ['group_temperature', '冲煮头', '°C', '#d95250'],
  ['mix_temperature', '混水温度', '°C', '#a76646'],
];
const active = new Set(['pressure', 'flow', 'weight']);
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
const right = () => width - 38;
const x = time => left + (time - start) / (end - start) * (right() - left);
const clamp = (n, min, max) => Math.max(min, Math.min(n, max));
const phaseName = point => phases[point.phase] || '';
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

export function focusInterval(event) {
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

export function showCurve(view, other, band = []) {
  points = withResistance(view.curve);
  markers = other ? [] : view.diagnostics.events;
  envelope = band;
  const skipped = view.curve_skipped;
  gapLimit = Math.max(0.8, 3 * view.features.sample_interval_stats.median);
  reference = withResistance(other?.curve || []);
  referenceGap = other && Math.max(0.8, 3 * other.features.sample_interval_stats.median);
  duration = Math.max(points.at(-1)?.time || 0, reference.at(-1)?.time || 0);
  sampleTimes = [...new Set([...points, ...reference].map(p => p.time))].sort((a, b) => a - b);
  const empty = !points.length || (other && !reference.length);
  find('#lineKey').textContent = other ? '实线为本杯 · 虚线为对比杯' : '虚线为目标值';
  if (envelope.length) find('#lineKey').textContent = '实线为本杯 · 虚线为黄金杯 · 色带为收藏的 10%–90% 区间';
  find('#noCurve').hidden = !empty;
  for (const el of [find('#plot'), find('#legend'), find('#chartFoot'), find('.chart .pair')]) {
    el.hidden = empty;
  }
  find('#legend').replaceChildren();
  for (const [key, name, unit, color] of series) {
    const button = document.createElement('button');
    button.textContent = name;
    button.title = name + ' · ' + unit;
    button.style.setProperty('--ink', color);
    button.setAttribute('aria-pressed', active.has(key));
    button.disabled = !available(key);
    button.onclick = () => {
      if (active.has(key)) active.delete(key);
      else active.add(key);
      button.setAttribute('aria-pressed', active.has(key));
      draw();
    };
    find('#legend').append(button);
  }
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

function axis(entries, secondary, top, bottom) {
  const channels = entries.filter(([key]) => available(key));
  if (!channels.length) return;
  let min = 0, max = 1;
  for (const [key] of channels) {
    for (const point of points) {
      min = Math.min(min, point[key] ?? 0);
      max = Math.max(max, point[key] ?? 0, reference.length ? 0 : point['target_' + key] ?? 0);
    }
    for (const point of reference) {
      min = Math.min(min, point[key] ?? 0);
      max = Math.max(max, point[key] ?? 0);
    }
    for (const point of envelope) {
      min = Math.min(min, point[key]?.[0] ?? 0);
      max = Math.max(max, point[key]?.[1] ?? 0);
    }
  }
  const low = Math.floor(min);
  const high = low + 5 * Math.ceil((max - low) / 5);
  const y = value => bottom - (value - low) / (high - low) * (bottom - top);
  ctx.fillStyle = '#60736c';
  ctx.textAlign = secondary ? 'left' : 'right';
  for (let i = 0; i <= 5; i++) {
    const value = low + i * ((high - low) / 5);
    ctx.fillText(value, secondary ? right() + 8 : left - 8, y(value) + 4, 29);
  }
  ctx.textAlign = secondary ? 'right' : 'left';
  const units = [...new Set(channels.map(item => item[2]))];
  ctx.fillText(units.join(' · '), secondary ? width - 1 : 1, 12);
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
      ctx.lineWidth = actual ? 2.2 : 1.6;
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
    if (cursor?.current?.[key] != null) {
      ctx.beginPath();
      ctx.arc(x(cursor.current.time), y(cursor.current[key]), 3.5, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
    }
  }
  ctx.restore();
}

function draw() {
  tooltip.hidden = true;
  width = canvas.clientWidth;
  height = canvas.clientHeight;
  if (!points.length || !width) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  ctx.scale(scale, scale);
  ctx.font = '11px Inter, sans-serif';
  const top = 37, bottom = height - 30;
  drawPhases(top, bottom);
  for (let i = 0; i <= 5; i++) {
    const row = top + i * (bottom - top) / 5;
    line(left, row, right(), row, '#dce6e0');
  }
  const ticks = Math.max(3, Math.floor((right() - left) / 65));
  for (let i = 0; i <= ticks; i++) {
    const time = start + (end - start) * i / ticks;
    const col = x(time);
    line(col, top, col, bottom, '#e3ebe6');
    ctx.textAlign = 'center';
    ctx.fillStyle = '#60736c';
    ctx.fillText(Number(time.toFixed(end - start < 2 ? 2 : 1)) + 's', col, bottom + 20);
  }
  const visible = series.filter(([key]) => active.has(key));
  const secondary = ([key]) => key === 'weight' || key.endsWith('temperature');
  axis(visible.filter(item => !secondary(item)), false, top, bottom);
  axis(visible.filter(secondary), true, top, bottom);
  find('#zoomOut').disabled = find('#resetZoom').disabled = start === 0 && end === duration;
  find('#zoomIn').disabled = end - start < 0.25;
  if (drag != null) {
    ctx.fillStyle = '#196a5130';
    ctx.fillRect(x(anchor), top, x(drag) - x(anchor), bottom - top);
  } else if (cursor) {
    const col = x(cursor.time);
    line(col, top, col, bottom, '#426f64');
    const values = [cursor.time.toFixed(2) + ' s  ' + (reference.length ? '本杯 / 对比杯' : phaseName(cursor.current))];
    for (const [key, name, unit] of series) {
      const target = reference.length ? cursor.other?.[key] : cursor.current['target_' + key];
      const actual = cursor.current?.[key]?.toFixed(2) ?? '—';
      const suffix = reference.length || target != null ? ' / ' + (target?.toFixed(2) ?? '—') : '';
      values.push(name + '  ' + actual + suffix + ' ' + unit);
    }
    tooltip.textContent = values.join('\n');
    tooltip.hidden = false;
    tooltip.style.left = clamp(col > width / 2 ? col - tooltip.offsetWidth - 12 : col + 12,
                               0, width - tooltip.offsetWidth) + 'px';
  }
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
function nearest(data, time, tolerance) {
  if (!data.length || time > data.at(-1).time) return null;
  const nearest = data.reduce((best, p) => Math.abs(p.time - time) < Math.abs(best.time - time) ? p : best);
  return Math.abs(nearest.time - time) <= tolerance / 2 ? nearest : null;
}

function selectTime(time) {
  const current = nearest(points, time, gapLimit);
  const other = nearest(reference, time, referenceGap);
  cursor = current || other ? { time: reference.length ? time : current.time, current, other } : null;
}

function inspect(event) {
  const col = event.clientX - canvas.getBoundingClientRect().left;
  const time = start + clamp((col - left) / (right() - left), 0, 1) * (end - start);
  selectTime(time);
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
canvas.onpointercancel = canvas.onpointerleave = canvas.onblur = () => {
  anchor = drag = cursor = null;
  draw();
};
canvas.onkeydown = event => {
  if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
  event.preventDefault();
  const inside = sampleTimes.filter(time => time >= start && time <= end);
  if (!inside.length) return;
  const time = event.key === 'ArrowRight'
    ? inside.find(t => !cursor || t > cursor.time) ?? inside.at(-1)
    : inside.findLast(t => !cursor || t < cursor.time) ?? inside[0];
  selectTime(time);
  draw();
};
new ResizeObserver(draw).observe(canvas);
