import { calendarStatus, daily, dailyValue, inWindow, median, priorities, stability } from './overview.js';
import { fmt } from './findings.js';
import { dailyScale } from './plot.js';

const flags = {
  scale_negative: '秤读数为负', scale_gap: '称重中断', scale_jump: '秤读数跳变', yield_delta: '液重偏差',
  low_flow: '高压低流量', resistance_drop: '阻力骤降', resistance: '萃取阻力', duration: '萃取时长',
  preinfusion: '预浸泡时长', pouring: '萃取段时长', temperature: '平均温度', temperature_sd: '温度波动',
  pressure_mae: '压力偏差', flow_mae: '流量偏差', temperature_mae: '温度偏差', pressurization: '升压时间',
};

function groupBy(rows, keys) {
  const groups = new Map();
  for (const row of rows) {
    for (const key of keys(row)) {
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(row);
    }
  }
  return [...groups].sort((a, b) => b[1].length - a[1].length);
}

function recipeName(row) {
  return [row.profile, fmt(row.target_dose, ' g') + ' → ' + fmt(row.target_yield, ' g')].join(' · ');
}

export function plot(canvas, points, index, columns, perShot = false) {
  const { clientWidth: width, clientHeight: height } = canvas;
  if (!width) return;
  const ctx = canvas.getContext('2d');
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  ctx.scale(scale, scale);
  const narrow = width < 380;
  ctx.font = (narrow ? '11px' : '12px') + ' system-ui';
  ctx.fillStyle = '#667973';
  ctx.textAlign = 'center';
  const values = points.map(point => point.value).filter(Number.isFinite);
  if (!values.length) {
    ctx.fillText('当前范围内暂无可用数据', width / 2, height / 2);
    return;
  }
  const ticks = dailyScale(values, columns);
  const min = ticks[0];
  const range = ticks.at(-1) - min;
  const step = (width - 56) / points.length;
  const x = i => 42 + step * (i + 0.5);
  const y = value => height - 30 - (height - 52) * (value - min) / range;
  const selected = x(index);
  const highlight = Math.min(50, Math.max(step, 8));
  ctx.fillStyle = '#e5f4ed';
  ctx.fillRect(selected - highlight / 2, 12, highlight, height - 42);
  for (const value of ticks) {
    ctx.fillStyle = '#546862';
    ctx.textAlign = 'right';
    ctx.fillText(fmt(value, '', 2), 34, y(value) + 4, 34);
    ctx.fillStyle = '#e0e9e5';
    ctx.fillRect(42, Math.round(y(value)), width - 56, 1);
  }
  ctx.fillStyle = '#6aa891';
  ctx.fillRect(Math.round(selected), 12, 1, height - 42);
  ctx.textAlign = 'center';
  ctx.lineWidth = 2.25;
  ctx.strokeStyle = '#168365';
  const multipleYears = points[0].day.slice(0, 4) !== points.at(-1).day.slice(0, 4);
  const spacing = multipleYears ? (narrow ? 66 : 78) : (narrow ? 46 : 54);
  const labelX = i => Math.min(x(i), width - spacing / 2 + 3);
  const dateLabel = day => day.slice(multipleYears ? 2 : 5).replaceAll('-', '/');
  const stride = Math.ceil(spacing / step);
  points.forEach(({ value, day }, i) => {
    if (i % stride === 0 && Math.abs(labelX(i) - labelX(index)) >= spacing) {
      ctx.fillStyle = '#546862';
      ctx.fillText(dateLabel(day), labelX(i), height - 7);
    }
    if (value == null || (columns && i === index)) return;
    ctx.fillStyle = '#389d81';
    if (columns) {
      const w = Math.min(34, Math.max(1, step * 0.68));
      ctx.beginPath();
      ctx.roundRect(x(i) - w / 2, y(value), w, y(0) - y(value), [4, 4, 0, 0]);
      ctx.fill();
    } else {
      const previous = points[i - 1];
      if (previous?.value != null && (perShot || Date.parse(day) - Date.parse(previous.day) === 86400000)) {
        ctx.beginPath();
        ctx.moveTo(x(i - 1), y(previous.value));
        ctx.lineTo(x(i), y(value));
        ctx.stroke();
      }
      ctx.beginPath();
      ctx.arc(x(i), y(value), 2.5, 0, Math.PI * 2);
      ctx.fill();
    }
  });
  ctx.fillStyle = '#075941';
  ctx.font = '600 12px system-ui';
  ctx.fillText(dateLabel(points[index].day), labelX(index), height - 7);
  const value = points[index].value;
  if (value == null) return;
  ctx.beginPath();
  if (columns && value > 0) {
    const w = Math.min(34, Math.max(3, step * 0.68));
    ctx.roundRect(selected - w / 2, y(value), w, y(0) - y(value), [4, 4, 0, 0]);
    ctx.fill();
  } else {
    ctx.arc(selected, y(value), 5.5, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = 'white';
    ctx.stroke();
  }
}

export function dashboard({ $, element, button, entry, records, show, taste, title, details, go, report: openReport }) {
  let days = 0;
  let data;
  let selected = [];
  let points = [];
  let index = 0;
  const canvas = $('#daily');
  const series = $('#series');
  const recipe = $('#trendRecipe');

  function point(i) {
    index = Math.max(0, Math.min(i, points.length - 1));
    const current = points[index];
    const action = $('#point');
    action.hidden = !current;
    action.disabled = !current?.rows.length;
    const date = action.querySelector('span');
    const value = action.querySelector('strong');
    if (current) {
      const count = series.value === 'count' ? '' : ' · ' + current.rows.length + ' 杯';
      date.textContent = current.day + count;
      value.textContent = dailyValue(series.value, current.value);
      action.onclick = () => records(current.day + (series.value === 'spread' ? ' 滚动样本' : ''), current.rows);
    } else {
      date.textContent = '当前范围内暂无可用数据';
      value.textContent = '';
      action.onclick = null;
    }
    plot(canvas, points, index, ['count', 'dose_g'].includes(series.value));
  }

  function trend() {
    const metric = series.value;
    recipe.hidden = metric !== 'spread';
    const rows = recipe.hidden ? selected : selected.filter(row => row.recipe === recipe.value);
    points = daily(rows, metric, data.today, days);
    const used = rows.filter(row => row.day && (metric === 'count' || Number.isFinite(row[recipe.hidden ? metric : 'duration_seconds'])));
    const coverage = [used.length === rows.length ? used.length + ' 杯样本' : '样本 ' + used.length + ' / ' + rows.length + ' 杯'];
    if (!days) coverage.push('仅列有数据的日期');
    if (metric === 'dose_g' || metric === 'ratio') {
      const n = origin => used.filter(row => row.dose_source === origin).length;
      coverage.push('手填 ' + n('manual') + ' · 源注释 ' + n('annotation') + ' · 同目标估算 ' + n('target'));
    }
    if (!recipe.hidden) coverage.push('截至当日最近 10 杯，满 5 杯显示时长中位绝对偏差');
    $('#coverage').textContent = coverage.join(' · ');
    point(Math.max(0, points.findLastIndex(p => p.rows.length)));
  }

  function locate(event) {
    const next = Math.floor((event.offsetX - 42) / (canvas.clientWidth - 56) * points.length);
    if (next !== index) point(next);
  }
  canvas.onpointermove = locate;
  canvas.onclick = event => { locate(event); $('#point').click(); };
  canvas.onkeydown = event => {
    if (event.key === 'Enter') $('#point').click();
    if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
      event.preventDefault();
      point(index + (event.key === 'ArrowRight' ? 1 : -1));
    }
  };
  new ResizeObserver(() => point(index)).observe(canvas);
  series.onchange = recipe.onchange = trend;

  function totals(rows, queue) {
    const target = $('#totals');
    target.replaceChildren();
    function tile(label, items, base, action = () => records(label, items)) {
      const tile = button('', action);
      tile.append(element('small', label), element('strong', items.length));
      if (base?.length) {
        const share = fmt(100 * items.length / base.length, '%');
        const description = '占' + (base === rows ? '萃取记录' : '有效样本') + '的 ' + share;
        tile.title = description;
        tile.setAttribute('aria-label', label + ' ' + items.length + ' 杯，' + description);
        tile.append(element('span', share));
      }
      tile.disabled = !items.length;
      target.append(tile);
    }
    tile('萃取记录', rows);
    tile('有效样本', selected, rows);
    tile('需关注', selected.filter(row => row.attention), selected);
    tile('已品饮', selected.filter(row => row.rating != null || row.satisfaction), selected);
    tile('待品饮', queue, selected, () => $('#allTastes').click());
    tile('缺少批次', selected.filter(row => !row.batch), selected, () => {
      $('#scopePick').value = 'unknown';
      $('#fromDay').value = days ? new Date(Date.parse(data.today) - (days - 1) * 86400000).toISOString().slice(0, 10) : '';
      $('#toDay').value = days ? data.today : '';
      $('#searchPick').value = '';
      go('organize');
    });
  }

  function beans() {
    const bag = $('#bag > div:last-child');
    const bean = data.active;
    bag.replaceChildren();
    if (!bean) {
      bag.append(element('strong', '还没选择咖啡豆'), element('p', '启用当前批次后，可自动关联新同步且缺少豆信息的萃取。'),
        button('选择或创建批次', () => $('#editBag').click()));
      return;
    }
    const rows = data.items.filter(row => row.eligible && row.batch === bean.batch);
    const best = rows.filter(row => row.rating != null).sort((a, b) => b.rating - a.rating)[0];
    const age = (Date.parse(data.today) - Date.parse(bean.roast_date)) / 86400000;
    const last = rows.find(row => row.setting);
    bag.append(element('strong', bean.name), element('p', [bean.roaster, bean.batch, bean.process].filter(Boolean).join(' · ')),
      element('p', age >= 0 ? '烘焙于 ' + bean.roast_date + ' · 豆龄 ' + age + ' 天' : '烘焙日期待补录'),
      element('p', last ? '最近研磨 · ' + (last.grinder || '') + ' ' + last.setting : '暂无研磨记录'),
      button('全部 ' + rows.length + ' 杯', () => records(bean.name, rows)));
    if (best) bag.append(button('最高评分 ' + best.rating + ' 分', () => show(best), 'link'));
  }

  function distribution(selector, groups, label) {
    const target = $(selector);
    target.replaceChildren();
    if (!groups.length) target.append(element('p', '暂无记录', 'small'));
    for (const [key, rows] of groups) {
      const name = label(key, rows);
      const control = button('', () => records(name, rows));
      const bar = element('progress');
      bar.max = selected.length;
      bar.value = rows.length;
      control.append(element('span', name), bar, element('b', rows.length + ' 杯'));
      target.append(control);
    }
  }

  function recent(row) {
    let info = details(row);
    const earlier = data.items.filter(other => other.eligible && other.recipe === row.recipe && other.day
      && Date.parse(other.local_time) < Date.parse(row.local_time)).slice(0, 30);
    if (earlier.length && row.duration_seconds != null) {
      const diff = row.duration_seconds - median(earlier.map(item => item.duration_seconds));
      info += ' · 较同配方前 ' + earlier.length + ' 杯中位数 ' + (diff > 0 ? '+' : '') + fmt(diff, ' s');
    }
    return entry(title(row), info, () => show(row));
  }

  function draw(report) {
    data = report;
    const rows = inWindow(data.items, data.today, days);
    selected = rows.filter(row => row.eligible);
    $('#calendar').textContent = calendarStatus(data);
    const queue = priorities(selected);
    totals(rows, queue);
    const groups = groupBy(selected, row => [row.recipe]);
    const choice = recipe.value;
    recipe.replaceChildren(...groups.map(([key, items]) => new Option(recipeName(items[0]) + ' · ' + items.length + ' 杯', key)));
    if (groups.some(([key]) => key === choice)) recipe.value = choice;
    trend();
    beans();
    $('#showAll').onclick = () => records('萃取记录', rows);
    const dated = selected.filter(row => row.day);
    $('#latestReport').disabled = !dated.length;
    $('#latestReport').onclick = () => openReport(dated[0], 'summary');
    const recipes = groupBy(dated, row => [row.recipe]);
    const counts = new Map(recipes.map(([key, items]) => [key, items.length]));
    $('#recipeTrends').disabled = !recipes.length;
    $('#recipeTrends').onclick = () => records('按配方查看趋势 · 选择区间内最近一杯',
      recipes.map(([, items]) => items[0]), row => openReport(row, 'trend'),
      row => recipeName(row) + ' · 所选时段 ' + counts.get(row.recipe) + ' 杯');
    $('#recent').replaceChildren(...selected.slice(0, 3).map(recent));
    if (!selected.length) $('#recent').textContent = '此范围内暂无有效样本';
    const reasons = new Map(queue.map(({ row, reasons }) => [row, reasons.join(' · ')]));
    const why = row => [reasons.get(row), details(row)].filter(Boolean).join(' · ');
    $('#allTastes').onclick = () => records('待品饮', [...reasons.keys()], taste, why);
    $('#shortlist').replaceChildren(...queue.slice(0, 3).map(({ row }) => entry(title(row), why(row), () => taste(row))));
    if (!queue.length) $('#shortlist').textContent = '暂无待品饮的萃取';
    distribution('#recipes', groups, (key, items) => recipeName(items[0]));
    distribution('#events', groupBy(selected, row => row.flags), key => flags[key] || '其他提示');
    const stable = stability(selected);
    $('#consistency').replaceChildren(...stable.map(({ rows, center, spread }) => entry(
      [rows[0].batch, rows[0].grinder, recipeName(rows[0])].join(' · '),
      '最近 ' + rows.length + ' 杯 · 中位数 ' + fmt(center, ' s') + (spread == null ? ' · 样本不足' : ' · 中位绝对偏差 ' + fmt(spread, ' s')),
      () => records('稳定性样本', rows))));
    if (!stable.length) $('#consistency').textContent = '补齐豆批次和磨豆机后可查看稳定性。';
  }

  for (const tab of document.querySelectorAll('[data-days]')) tab.onclick = () => {
    for (const item of tab.parentElement.children) item.setAttribute('aria-pressed', item === tab);
    days = Number(tab.dataset.days);
    draw(data);
  };
  return { draw };
}
