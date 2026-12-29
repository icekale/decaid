import { adviceCopy, date, doseLabels, fmt, percent } from './findings.js';
import { plot } from './dashboard.js';
import { tastingLabel } from './feedback.js';

const metrics = {
  duration: ['总时长', 's'], preinfusion: ['预浸泡', 's'], pouring: ['萃取段', 's'], pressurization: ['建压至 2 bar', 's'],
  pressure: ['平均压力', 'bar'], flow: ['平均流量', 'mL/s'], resistance: ['粉饼阻力', 'bar·s/mL'],
  temperature: ['冲煮头温度', '°C'], temperature_mae: ['温度绝对偏差', '°C'], yield_delta: ['液重与目标差', 'g'],
};
const scopes = { recipe: '同配方', batch: '同豆批次', grinder: '同磨豆机', all: '全部历史', golden: '黄金萃取', high: '评分 ≥ 8 分' };
const unavailable = {
  ineligible: '仅分析有效的意式萃取。请核对配方、数据完整性和标注状态。',
  unknown_time: '萃取时间缺少有效时区，无法确定先后顺序。可以查看相似萃取。',
  refresh: '标注已变化，请刷新后查看报告。',
  missing_batch: '本杯缺少豆批次，请先补充豆批次。', missing_grinder: '本杯缺少磨豆机信息，请先补充磨豆机。',
  insufficient: '可用采样不足，或曲线共同时间过短。',
};
const changes = { collecting: '样本不足', observation: '仅观察', steady: '未见持续变化', rising: '持续上升', falling: '持续下降' };
export const signed = (value, digits = 2) => (value >= 0.5 * 10 ** -digits ? '+' : '') + fmt(value, '', digits);
const valueOf = (key, value) => fmt(value, ' ' + metrics[key][1], 2);
const direction = item => ['rising', 'falling'].includes(item.status);
const checkupChannels = { pressure: ['pressure'], flow: ['flow'], temperature: ['group_temperature'],
  resistance: ['resistance'], consistency: ['pressure', 'flow'], data: ['weight'] };

export function checkupInterval(view, key, event) {
  if (event) return view.diagnostics.events.find(marker => marker.kind === event.kind
    && marker.start === event.start && marker.end === event.end) || event;
  const segment = key === 'resistance' && view.report.segments?.pouring;
  return segment ? { start: segment[0], end: segment[1] } : { start: 0, end: view.curve.at(-1).time };
}

export function sameShot(expected, actual, source = expected.source_instance) {
  return source === actual.source_instance && expected.source_shot_id === actual.source_shot_id
    && expected.current_revision_id === actual.current_revision_id && expected.version === actual.version;
}

export function checkComparison(selected, current, expected, other) {
  if (other.source_instance !== selected.source_instance) throw new Error('来源已变更，请刷新。');
  if (!expected) return;
  if (!sameShot(selected, current) || !current.bean.eligible) throw new Error('本杯已变化，请刷新报告。');
  if (!sameShot(expected, other, selected.source_instance) || !other.bean.eligible) throw new Error('对比杯已变化，请刷新报告。');
}

export function dialLabel({ setting, inferred_grind }) {
  return (inferred_grind ? '豆批次默认刻度 ' : '刻度 ') + (setting ?? '—');
}

export function trendNotes({ points, scope, mixed, ambiguous_time }) {
  const current = points.at(-1);
  const notes = [];
  if (scope === 'setup') {
    notes.push([current.batch, current.grinder, dialLabel(current),
      doseLabels[current.dose_source] + ' ' + fmt(current.dose_g, ' g', 2)].join(' · '));
    if (mixed) notes.push('近期有不同设置或记录不全的萃取，仅统计与本杯设置一致的连续记录。');
  } else {
    if (current.inferred_grind) notes.push('豆批次默认刻度为 ' + current.setting + '，请确认并补录本杯刻度。');
    const missing = [!current.batch && '豆批次', !current.grinder && '磨豆机',
      (!current.setting || current.inferred_grind) && '实际研磨刻度',
      (!current.dose_g || current.dose_source === 'target') && '实际粉量'].filter(Boolean);
    notes.push('缺少' + missing.join('、') + '。' + (mixed ? '期间设置或记录完整度有变化。' : '') + '仅展示配方变化。');
  }
  if (ambiguous_time) notes.push('有多杯萃取时间相同，无法确定先后，趋势从这些记录之后开始。');
  return notes;
}

export function createReport({ $, element, request, openComparison, reviewUrl, evidence, describe, statuses }) {
  const body = $('#reportBody');
  let section = 'summary';
  let scope = 'recipe';
  let selected;
  const note = text => element('p', text, 'small');
  let drawPlot = () => {};
  const observer = new ResizeObserver(() => drawPlot());

  function button(text, action, css) {
    const control = element('button', text, css);
    control.onclick = action;
    return control;
  }

  function checkup(view) {
    const grid = element('div', null, 'checkup');
    const labels = { pressure: '压力', flow: '流量', temperature: '冲煮头温度', resistance: '粉饼阻力',
      consistency: '执行一致性', data: '数据完整度' };
    for (const [key, title] of Object.entries(labels)) {
      const item = view.checkup[key];
      if (!item || item.status === 'ineligible') continue;
      const block = element('section');
      const header = element('div', null, 'bar');
      const lines = [];
      let value;
      if (key === 'data') {
        value = percent(item.coverage);
        lines.push(item.frames + ' 帧 · ' + (item.complete ? '遥测完整' : '遥测不足'),
          item.scale ? '秤覆盖率 ' + percent(item.scale_coverage) : '缺少秤数据');
      } else {
        const metric = key === 'consistency' ? 'duration' : key;
        const display = n => valueOf(metric, n);
        value = display(item.value);
        if (key === 'consistency') {
          value = percent(view.assessment.process_consistency.subscore);
          if (item.value != null) lines.push('总时长 ' + display(item.value));
        } else if (key === 'resistance') lines.push('萃取段压力 / 流量中位数');
        else {
          lines.push('波动 σ ' + display(item.stddev) + ' · 覆盖 ' + percent(item.coverage));
          lines.push(item.mae == null ? '目标偏差不可用' : '平均绝对偏差 ' + display(item.mae));
        }
        if (item.status === 'ready' && item.delta != null) {
          const basis = key === 'consistency' ? '时长较前 ' : '较前 ';
          lines.push(basis + item.samples + ' 杯中位数 ' + signed(item.delta) + ' ' + metrics[metric][1]);
        } else if (item.status === 'missing') lines.push('有效信号不足');
        else if (changes[item.status]) lines.push('此前 ' + item.samples + ' 杯 · ' + changes[item.status]);
      }
      const focus = event => evidence(checkupInterval(view, key, event), checkupChannels[key]);
      const link = button(title, () => focus(item.events[0]), 'link');
      link.title = '查看' + title + '对应曲线';
      header.append(view.curve.length > 1 ? link : element('b', title), element('strong', value));
      block.append(header, ...lines.map(line => element('small', line)));
      if (item.events.length) {
        const alerts = element('div', null, 'reportAlerts');
        for (const event of item.events) {
          const label = fmt(event.start) + '–' + fmt(event.end, ' s') + '　' + describe(event);
          alerts.append(button(label, () => focus(event)));
        }
        block.append(alerts);
      }
      grid.append(block);
    }
    body.append(grid);
  }

  function summary(view) {
    const { report, diagnostics } = view;
    const { samples, dose_g, dose_source, yield_g, segments } = report;
    const title = diagnostics.events.length ? '发现 ' + diagnostics.events.length + ' 处需要核对的变化' : statuses[diagnostics.status];
    const headline = element('div', null, 'bar');
    headline.append(element('h2', '本杯体检 · ' + title), element('small', tastingLabel(view.review) || '口感待品饮'));
    const facts = [dose_g && doseLabels[dose_source] + ' ' + fmt(dose_g, ' g', 2),
      (view.metrics.manual_yield_g != null ? '实测液重 ' : '标注液重 ') + fmt(yield_g, ' g', 2)];
    body.append(headline, note(facts.filter(Boolean).join(' · ')));
    checkup(view);
    body.append(note('点击指标或提示查看曲线。执行一致性反映设定值跟踪情况。'));
    const advice = adviceCopy(view.advice);
    body.append(element('h2', '下一杯 · ' + advice.title), note(advice.detail));
    const { duration, preinfusion, pouring } = report.metrics;
    if (duration.delta != null && duration.samples >= diagnostics.minimum) {
      const stages = [['预浸泡', preinfusion], ['萃取段', pouring]]
        .filter(([, item]) => item.delta != null && item.samples >= diagnostics.minimum)
        .map(([name, item]) => name + ' ' + signed(item.delta) + ' s');
      const change = Math.abs(duration.delta) < 0.005 ? '与中位数相同'
        : '比历史中位数' + (duration.delta > 0 ? '长 ' : '短 ') + fmt(Math.abs(duration.delta), ' s', 2);
      body.append(element('p', '本杯用时 ' + fmt(duration.value, ' s', 2) + '，' + change + '。'
        + (stages.length ? '各阶段与历史中位数相比，' + stages.join('，') + '。' : '')));
    }
    const scopeText = '同配方、同目标 · 此前 ' + samples + ' 杯';
    body.append(element('h2', scopeText));
    body.append(note('各项按有效杯数统计，满 ' + report.trend.observations + ' 杯可观察，满 ' + diagnostics.minimum + ' 杯后判断历史偏离。'));
    const table = element('table');
    const head = table.createTHead().insertRow();
    for (const label of ['指标', '本杯', '中位数', '差值', '杯数']) head.append(element('th', label));
    const rows = table.createTBody();
    for (const [key, item] of Object.entries(report.metrics)) {
      const [label, unit] = metrics[key];
      const row = rows.insertRow();
      const name = row.insertCell();
      const interval = segments[key === 'resistance' ? 'pouring' : key];
      if (interval) name.append(button(label, () => evidence({ start: interval[0], end: interval[1] }), 'link'));
      else name.append(label);
      name.append(element('small', ' ' + unit));
      for (const value of [fmt(item.value, '', 2), fmt(item.median, '', 2), signed(item.delta), item.samples]) {
        row.insertCell().textContent = value;
      }
    }
    body.append(table, note('粉饼阻力取萃取段压力与流量之比的中位数。液重偏差按源端标注计算。'));
  }

  async function similar(view) {
    const header = element('div', null, 'bar');
    const select = element('select');
    select.setAttribute('aria-label', '相似萃取范围');
    for (const [value, label] of Object.entries(scopes)) select.add(new Option(label, value));
    select.value = scope;
    select.onchange = () => { scope = select.value; draw(view); };
    header.append(element('h2', '相似萃取'), select);
    const status = note('正在对齐曲线…');
    status.role = 'status';
    const list = element('div', null, 'labList');
    body.append(header, note('搜索同一来源的全部时间，含本杯之后的记录。相似度仅反映萃取过程。'), status, list);
    try {
      const path = reviewUrl(view.source_shot_id).replace(/review$/, 'similar?scope=' + scope);
      const data = await request(path);
      if (!body.contains(list)) return;
      if (!sameShot(view, data)) throw new Error('本杯已变化，请刷新。');
      if (data.status !== 'ready') {
        status.textContent = unavailable[data.status] || '没有其他符合「' + scopes[scope] + '」条件的有效萃取。';
        return;
      }
      status.textContent = '按指纹筛出 ' + data.screened + ' 杯，显示最相似的 ' + data.items.length + ' 杯。点击叠加曲线。';
      for (const row of data.items) {
        const control = button('', () => openComparison(row.source_shot_id, row));
        const line = element('span', null, 'bar');
        line.append(element('b', date(row.shot_timestamp)), element('strong', fmt(row.similarity, '%')));
        control.append(line, element('span', [row.profile, fmt(row.duration, ' s'), dialLabel(row),
          row.rating == null ? '未评分' : row.rating + ' 分'].join(' · ')));
        if (!row.same_recipe) control.append(element('span', '配方或目标不同，仅供参考', 'crossRecipe'));
        control.append(element('small', '时间重叠 ' + percent(row.overlap) + ' · 采样覆盖 ' + percent(row.coverage)
          + ' · 阶段一致 ' + percent(row.phase_agreement)));
        list.append(control);
      }
      body.append(note('按时间、压力、流量和温度初筛。每 0.1 秒对齐，按压力、流量、冲煮头温度的偏差、时长差和阶段错位排序。'));
    } catch (error) {
      status.textContent = error.message;
    }
  }

  function trend({ report }) {
    const { points, metrics: series, scope, observations, minimum, rolling } = report.trend;
    const current = points.at(-1);
    const setup = scope === 'setup';
    body.append(element('h2', (setup ? '同批次、同设置' : '同配方观察') + ' · ' + points.length + ' 杯'));
    body.append(note(date(points[0].shot_timestamp) + ' 至 ' + date(current.shot_timestamp) + ' · 截至本杯'));
    body.append(...trendNotes(report.trend).map(note));
    const tabs = element('div', null, 'trendMetrics');
    const caption = element('p');
    const detail = note('');
    const canvas = element('canvas');
    const records = element('details');
    records.append(element('summary', '查看相关萃取'));
    const list = element('div', null, 'labList');
    records.append(list);
    body.append(tabs, caption, canvas, detail, records);
    function choose(key) {
      for (const control of tabs.children) control.setAttribute('aria-pressed', control.dataset.metric === key);
      const item = series[key];
      const unit = metrics[key][1];
      const label = metrics[key][0] + ' · ' + item.samples + ' 杯';
      canvas.hidden = item.samples < observations;
      if (canvas.hidden) {
        caption.textContent = label + '，满 ' + observations + ' 杯后展示变化。';
        detail.textContent = '';
        drawPlot = () => {};
      } else {
        caption.textContent = label + ' · 首尾各 ' + rolling + ' 个有效值的中位数 ' + valueOf(key, item.start) + ' → ' + valueOf(key, item.end);
        const values = points.map(p => ({ day: date(p.shot_timestamp).slice(0, 10), value: p[key] }));
        canvas.setAttribute('aria-label', caption.textContent);
        drawPlot = () => plot(canvas, values, points.length - 1, false, true);
        drawPlot();
        detail.textContent = '每杯斜率 ' + signed(item.slope, 4) + ' ' + unit + ' · 起始中位绝对偏差 ' + valueOf(key, item.mad)
          + ' · 变化门槛 ' + valueOf(key, item.threshold);
      }
      list.replaceChildren();
      for (const p of [...points].reverse()) {
        const control = button('', () => openComparison(p.source_shot_id, p));
        control.disabled = p === current;
        control.append(element('b', date(p.shot_timestamp) + ' · ' + valueOf(key, p[key]) + (p === current ? ' · 本杯' : '')),
          element('small', [p.batch, p.grinder, p.setting && dialLabel(p),
            p.dose_g && doseLabels[p.dose_source] + ' ' + fmt(p.dose_g, ' g', 2)].filter(Boolean).join(' · ')));
        list.append(control);
      }
    }
    for (const [key, item] of Object.entries(series)) {
      const control = button('', () => choose(key));
      control.dataset.metric = key;
      control.append(metrics[key][0], element('small', changes[item.status]));
      tabs.append(control);
    }
    choose(Object.keys(series).find(key => direction(series[key])) || 'duration');
    observer.observe(canvas);
    body.append(note('最多取最近 30 杯。相同设置下至少 ' + minimum + ' 杯有有效测量值，最近 3 杯均有记录、滚动中位数连续越过门槛且斜率同向才提示漂移。请结合豆龄、环境和机器状态复核。'));
  }

  function draw(view) {
    selected = view;
    observer.disconnect();
    drawPlot = () => {};
    for (const tab of $('#shotReport .options').children) tab.setAttribute('aria-pressed', tab.dataset.report === section);
    body.replaceChildren();
    if (section === 'similar' && view.report.status !== 'refresh') similar(view);
    else if (view.report.status !== 'ready') {
      body.append(note(unavailable[view.report.status]));
      if (section === 'summary' && view.report.status !== 'refresh') checkup(view);
    }
    else if (section === 'trend') trend(view);
    else summary(view);
  }

  for (const tab of $('#shotReport .options').children) tab.onclick = () => { section = tab.dataset.report; draw(selected); };
  return { draw, select: value => { section = value; } };
}
