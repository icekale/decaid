import { fmt } from './findings.js';

const DAY = 86400000;
const dateKey = ms => new Date(ms).toISOString().slice(0, 10);
const units = {
  count: '杯', duration_seconds: 's', pressure: 'bar', flow: 'mL/s', temperature: '°C',
  rating: '分', dose_g: 'g', spread: 's',
};

export function dailyValue(metric, value) {
  if (!Number.isFinite(value)) return '—';
  if (metric === 'ratio') return '1∶' + fmt(value, '', 2);
  return fmt(value, ' ' + units[metric], 2);
}

export function calendarStatus({ items, today, timezone }) {
  const unknown = items.filter(row => !row.day).length;
  const future = items.filter(row => row.day > today).length;
  const parts = [timezone, '截至 ' + today];
  if (unknown) parts.push(unknown + ' 杯时间不确定，仅计入全部');
  if (future) parts.push(future + ' 杯日期晚于今天，仅计入全部，请核对设备时间');
  return parts.join(' · ');
}

export function inWindow(items, today, days) {
  if (!days) return items;
  const since = dateKey(Date.parse(today) - (days - 1) * DAY);
  return items.filter(row => row.day && row.day >= since && row.day <= today);
}

export function daily(items, metric, today, days) {
  const buckets = new Map();
  for (let i = days - 1; i >= 0; i--) buckets.set(dateKey(Date.parse(today) - i * DAY), []);
  for (const row of items) {
    const field = metric === 'spread' ? 'duration_seconds' : metric;
    if (!row.day || !row.eligible || (field !== 'count' && !Number.isFinite(row[field]))) continue;
    if (!buckets.has(row.day)) buckets.set(row.day, []);
    buckets.get(row.day).push(row);
  }
  const window = [];
  return [...buckets.keys()].sort().map(day => {
    const rows = buckets.get(day);
    let value = null;
    if (metric === 'spread' && rows.length) {
      window.push(...[...rows].reverse());
      if (window.length > 10) window.splice(0, window.length - 10);
      return { day, value: spread(window), rows: [...window].reverse() };
    }
    if (metric === 'count') value = rows.length;
    else if (rows.length && metric !== 'spread') {
      const sum = rows.reduce((total, row) => total + row[metric], 0);
      value = metric === 'dose_g' ? sum : sum / rows.length;
    }
    return { day, value, rows };
  });
}

export function median(numbers) {
  if (!numbers.length) return null;
  const sorted = [...numbers].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function spread(rows) {
  if (rows.length < 5) return null;
  const center = median(rows.map(row => row.duration_seconds));
  return median(rows.map(row => Math.abs(row.duration_seconds - center)));
}

export function stability(items) {
  const groups = new Map();
  for (const row of items) {
    if (!row.eligible || !row.day || !row.batch || !row.grinder || !row.recipe || !Number.isFinite(row.duration_seconds)) continue;
    const key = JSON.stringify([row.batch, row.recipe, row.grinder]);
    if (!groups.has(key)) groups.set(key, []);
    const rows = groups.get(key);
    if (rows.length < 10) rows.push(row);
  }
  return [...groups.values()].sort((a,b) => b.length - a.length).map(rows => {
    const center = median(rows.map(row => row.duration_seconds));
    return { rows, center, spread: spread(rows) };
  });
}

export function priorities(items) {
  const key = row => JSON.stringify([row.recipe, row.batch, row.grinder, row.setting]);
  const rated = new Set(items.filter(row => row.eligible && row.rating != null).map(key));
  const seen = new Set();
  const queue = [];
  for (const row of items) {
    if (!row.eligible || row.rating != null || row.satisfaction) continue;
    const trial = key(row);
    const reasons = [];
    if (queue.length < 3 && row.day) reasons.push('近期萃取');
    if (row.attention) reasons.push('需关注');
    else if (row.flags.length) reasons.push('曲线有提示');
    if (row.golden || row.similarity >= 90) reasons.push(row.golden ? '黄金萃取' : '接近黄金萃取');
    if (row.batch && row.grinder && row.setting && !rated.has(trial) && !seen.has(trial)) reasons.push('该刻度缺少评分');
    seen.add(trial);
    queue.push({ row, reasons, rank: reasons.length + (row.attention ? 1 : 0) });
  }
  return queue.sort((a,b) => b.rank - a.rank);
}
