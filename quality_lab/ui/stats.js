import { date as localDate } from './findings.js';

const $ = selector => document.querySelector(selector);
const metrics = {
  duration_seconds: ['萃取时长', 's', 1],
  actual_yield: ['标注液重', 'g', 1],
  actual_dose_weight: ['标注粉量', 'g', 1],
  ratio: ['标注粉液比', '', 2],
  consistency: ['执行一致性', '%', 1],
  pressure_mae: ['压力偏差', 'bar', 2],
  flow_mae: ['流量偏差', 'mL/s', 2],
  rating: ['本地评分', '分', 1],
  manual_dose_g: ['实测粉量', 'g', 1],
  manual_yield_g: ['实测液重', 'g', 1],
  manual_ratio: ['实测粉液比', '', 2],
  manual_tds: ['实测 TDS', '%', 2],
  manual_ey: ['实测 EY', '%', 2],
};
const canvas = $('#trend');
const ctx = canvas.getContext('2d');
const selector = $('#metric');
let shot, series, highlight;

function format(key, value, delta = false) {
  if (!Number.isFinite(value)) return '—';
  const [, unit, digits] = metrics[key];
  const scaled = key === 'consistency' ? value * 100 : value;
  const number = Number(scaled.toFixed(digits));
  const prefix = delta && number > 0 ? '+' : '';
  if (key.endsWith('ratio') && !delta) return '1∶' + number;
  if (key === 'consistency' && delta) return prefix + number + ' 个百分点';
  return prefix + number + (unit ? ' ' + unit : '');
}

function difference(key, value, reference) {
  return value == null || reference == null ? '—' : format(key, value - reference, true);
}

function row(values, tag = 'td') {
  const tr = document.createElement('tr');
  for (const value of values) {
    const cell = document.createElement(tag);
    cell.textContent = value;
    tr.append(cell);
  }
  return tr;
}

function table(title, columns, rows, note) {
  $('#numbers').hidden = false;
  $('#numbers h2').textContent = title;
  for (const tr of rows) {
    Array.from(tr.cells).forEach((cell, i) => { cell.dataset.label = columns[i]; });
  }
  $('#numbers thead').replaceChildren(row(columns, 'th'));
  $('#numbers tbody').replaceChildren(...rows);
  $('#numbers p').textContent = note;
}

export function showComparison(view, other) {
  const rows = [];
  for (const [key, [label]] of Object.entries(metrics)) {
    const current = view.metrics[key], reference = other.metrics[key];
    if (current == null && reference == null) continue;
    rows.push(row([label, format(key, current), format(key, reference), difference(key, current, reference)]));
  }
  const grind = item => item.advice.current?.grind || item.bean.grind_setting || '—';
  if (grind(view) !== '—' || grind(other) !== '—') rows.push(row(['研磨刻度', grind(view), grind(other), '—']));
  const temps = item => item.advice.current?.temperatures.join(' → ') || '—';
  if (temps(view) !== '—' || temps(other) !== '—') rows.push(row(['配方温度 °C', temps(view), temps(other), '—']));
  const dose = item => item.features.targets.target_dose_weight.value;
  if (dose(view) || dose(other)) rows.push(row(['目标粉量', format('actual_dose_weight', dose(view)),
    format('actual_dose_weight', dose(other)), difference('actual_dose_weight', dose(view), dose(other))]));
  const same = [view.dose_matches_target && '本杯', other.dose_matches_target && '对比杯'].filter(Boolean);
  const source = same.length ? same.join('和') + '的标注粉量与目标相同，可能影响标注粉液比。' : '';
  table('指标对比', ['指标', '本杯', '对比杯', '差值'], rows,
    '差值为本杯减去对比杯。压力和流量偏差为平均绝对偏差。' + source + '实测值取自已纳入的本地标注。');
}

export function showStats(view) {
  shot = view;
  const { shots, metrics: summary, minimum } = view.baseline;
  const name = view.profile_display || '未命名配方';
  $('#cohort').textContent = name + ' · 本杯之前的同配方有效记录 ' + shots.length + ' 杯';
  $('#trendPanel').hidden = !shots.length;
  if (!shots.length) {
    $('#numbers').hidden = true;
    series = null;
    $('#cohort').textContent += view.baseline.accepted_only
      ? '。暂无符合条件的标注，可取消勾选查看未标注记录。'
      : '。需要更早的同配方记录，清洁与测试记录不计入。';
    return;
  }
  const rows = [];
  for (const [key, [label]] of Object.entries(metrics)) {
    const stats = summary[key];
    const current = view.metrics[key];
    if (!stats.count && current == null) continue;
    rows.push(row([label, format(key, current), format(key, stats.mean), format(key, stats.median),
      difference(key, current, stats.median), stats.count]));
  }
  table('分项统计', ['指标', '本杯', '平均值', '中位数', '较中位数', '杯数'], rows,
    '每项至少 ' + minimum + ' 个有效值才建立基线。排除已删除、已排除、待复核、遥测不完整及液重非正的记录。历史中有 '
    + view.baseline.dose_matches_target_count + ' 杯标注粉量与目标相同，可能影响标注粉液比。实测值取自已纳入的本地标注。');
  selectMetric();
}

function selectMetric() {
  const key = selector.value;
  const { shots, metrics: summary, minimum } = shot.baseline;
  const stats = summary[key];
  series = [...shots, shot];
  highlight = series.length - 1;
  const range = stats.median == null ? '还需 ' + (minimum - stats.count) + ' 杯' :
    format(key, stats.low) + ' – ' + format(key, stats.high);
  const values = $('#trendValues');
  values.replaceChildren();
  for (const [label, value] of [['本杯', format(key, shot.metrics[key])], ['历史中位数', format(key, stats.median)], ['常见范围', range]]) {
    const cell = document.createElement('div');
    const name = document.createElement('small');
    name.textContent = label;
    const number = document.createElement('strong');
    number.textContent = value;
    cell.append(name, number);
    values.append(cell);
  }
  $('#trendKey small').textContent = stats.median == null ? '有效历史 ' + stats.count + ' 杯 · 至少需要 ' + minimum + ' 杯' : '浅色带为中间 50% · 虚线为中位数';
  drawTrend();
}

const left = 46;
const right = 18;
function drawTrend() {
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!series || !width) return;
  const key = selector.value;
  const stats = shot.baseline.metrics[key];
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  ctx.scale(scale, scale);
  const values = series.map(item => item.metrics[key]);
  const present = values.filter(Number.isFinite);
  const last = series.length - 1;
  const date = i => localDate(series[i].shot_timestamp).slice(0, 10).replaceAll('-', '/');
  $('#reading').textContent = (highlight === last ? '本杯' : date(highlight)) + ' · ' + format(key, values[highlight]);
  ctx.font = '11px Inter, sans-serif';
  ctx.fillStyle = '#61746e';
  if (!present.length) {
    ctx.textAlign = 'center';
    ctx.fillText('暂无' + metrics[key][0] + '数据', width / 2, height / 2);
    return;
  }
  const low = Math.min(...present), high = Math.max(...present);
  const pad = Math.max((high - low) * .12, key === 'consistency' ? .01 : .05);
  const min = Math.max(0, low - pad), max = high + pad;
  const top = 14, bottom = height - 26;
  const x = index => left + index / last * (width - left - right);
  const y = value => bottom - (bottom - top) * (value - min) / (max - min);
  const line = (yPos, color) => {
    ctx.beginPath();
    ctx.strokeStyle = color;
    ctx.moveTo(left, yPos);
    ctx.lineTo(width - right, yPos);
    ctx.stroke();
  };
  ctx.textAlign = 'right';
  for (let i = 0; i <= 4; i++) {
    const value = min + (max - min) * i / 4;
    line(y(value), '#e1eae5');
    const tick = key === 'consistency' ? value * 100 : value;
    ctx.fillText(+tick.toFixed(2), left - 8, y(value) + 4, left - 10);
  }
  if (stats.median != null) {
    ctx.fillStyle = '#25927322';
    ctx.fillRect(left, y(stats.high), width - left - right, y(stats.low) - y(stats.high));
    ctx.setLineDash([5, 4]);
    line(y(stats.median), '#528a78');
    ctx.setLineDash([]);
  }
  ctx.textAlign = 'center';
  ctx.fillStyle = '#61746e';
  const step = Math.max(1, Math.ceil(last / Math.max(1, Math.floor((width - left - right) / 72))));
  for (let i = 0; i < last; i += step) {
    if (x(last) - x(i) > 45) ctx.fillText(date(i).slice(5), x(i), height - 5);
  }
  ctx.fillText('本杯', x(last), height - 5);
  ctx.beginPath();
  ctx.moveTo(x(highlight), top);
  ctx.lineTo(x(highlight), bottom);
  ctx.strokeStyle = '#a8c5bb';
  ctx.stroke();
  ctx.beginPath();
  values.forEach((value, i) => {
    if (value == null) return;
    if (values[i - 1] == null) ctx.moveTo(x(i), y(value));
    else ctx.lineTo(x(i), y(value));
  });
  ctx.strokeStyle = '#188269';
  ctx.lineWidth = 2;
  ctx.stroke();
  values.forEach((value, i) => {
    if (value == null) return;
    ctx.beginPath();
    ctx.arc(x(i), y(value), i === highlight || i === last ? 5 : last > 50 ? 1.6 : 3, 0, 2 * Math.PI);
    ctx.fillStyle = i === last ? '#bc6620' : '#11654f';
    ctx.fill();
    if (i === highlight || i === last) {
      ctx.strokeStyle = 'white';
      ctx.stroke();
    }
  });
}

for (const [key, [name, unit]] of Object.entries(metrics)) {
  selector.add(new Option(unit ? name + ' · ' + unit : name, key));
}
selector.onchange = selectMetric;
canvas.onpointerdown = canvas.onpointermove = event => {
  const position = (event.offsetX - left) / (canvas.clientWidth - left - right);
  highlight = Math.round(Math.min(1, Math.max(0, position)) * (series.length - 1));
  drawTrend();
};
canvas.onkeydown = event => {
  if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
  event.preventDefault();
  highlight = Math.min(series.length - 1, Math.max(0, highlight + (event.key === 'ArrowLeft' ? -1 : 1)));
  drawTrend();
};
new ResizeObserver(drawTrend).observe(canvas);
