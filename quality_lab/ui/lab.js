import { date, fmt } from './findings.js';
import { focusInterval, showCurve } from './chart.js';
import { showComparison } from './stats.js';
import { setupGrinder, omitGrinderDefaults } from './grinders.js';
import { setupDialImport } from './catalog.js';
import { satisfaction, nextActions, preferences, preferenceFields, matchesPrevious, previousLabel, comparisonKeys, stalePreference, staleLabel,
  tastingLabel, mergeFeedback, setupButton, discardStaleSetup } from './feedback.js';

const $ = selector => document.querySelector(selector);
const metrics = {
  duration: ['总时长', ' s'], preinfusion: ['预浸泡时长', ' s'], pouring: ['萃取段时长', ' s'],
  resistance: ['萃取段压力 / 流量', ' bar·s/mL'], temperature: ['冲煮头平均温度', ' °C'],
  temperature_sd: ['冲煮头温度波动', ' °C'], pressure_mae: ['压力偏差', ' bar'], flow_mae: ['流量偏差', ' mL/s'],
  temperature_mae: ['温度偏差', ' °C'], pressurization: ['建压至 2 bar 耗时', ' s'],
};
export const statuses = { attention: '需关注', hint: '单项提示', typical: '未见明显偏离', collecting: '积累基线中', skipped: '暂不分析' };
const reasons = { missing_batch: '请先为本杯指定豆批次并保存。', skipped: '请选择数据完整、可纳入分析的意式萃取。',
  insufficient: '采样间断或共同时间过短，无法可靠对齐。', empty: '同一批豆、同一配方还没有黄金萃取。',
  reference: '这是本组唯一可用的黄金萃取。' };

export function describe(event) {
  const { kind, value, pressure, rise } = event;
  if (kind === 'scale_negative') return '秤读数为 ' + value + ' g，检查归零和容器。';
  if (kind === 'yield_delta') return '标注液重 ' + fmt(event.actual, ' g') + '，目标 ' + fmt(event.target, ' g')
    + '，前 ' + event.samples + ' 杯液重与目标差值的中位数为 ' + event.median + ' g。请核对停泵和称重。';
  if (kind === 'scale_gap') return '称重中断 ' + value + ' 秒，检查秤的连接。';
  if (kind === 'scale_jump') return '秤读数跳变 ' + value + ' g，检查移杯或归零。';
  if (kind === 'low_flow') return '持续高压低流量 · ' + pressure + ' bar，' + value + ' mL/s，检查粉饼阻塞或配方限流。';
  if (kind === 'resistance_drop') return '压力下降 ' + value + ' bar，流量增加 ' + rise + ' mL/s，检查布粉和通道效应。';
  const [label, unit] = metrics[kind];
  const direction = kind === 'duration' ? (event.deviation < 0 ? '偏快' : '偏慢') : (event.deviation < 0 ? '偏低' : '偏高');
  return label + direction + ' · ' + value + unit + '，前 ' + event.samples + ' 杯中位数 ' + event.median + unit;
}

export function showDiagnostics(report) {
  $('#diagnosis').textContent = statuses[report.status];
  $('#diagnosis').className = report.status;
  const scope = '同配方、同目标的较早记录 ' + report.samples + ' 杯';
  const caption = { skipped: '仅分析有效的意式萃取。请核对记录状态、数据完整性及配方。',
    collecting: scope + '，积累到 ' + report.minimum + ' 杯后比较历史偏差。',
    attention: scope + '，多个独立指标出现偏离。请结合实际出液核对。' };
  $('#sampleScope').textContent = (caption[report.status] || scope) + (report.events.length ? ' 点击提示定位曲线。' : '');
  $('#alerts').replaceChildren();
  for (const event of report.events) {
    const button = document.createElement('button');
    const interval = document.createElement('time');
    interval.textContent = fmt(event.start, '') + '–' + fmt(event.end, ' s');
    button.append(interval, describe(event));
    button.onclick = () => focusInterval(event);
    $('#alerts').append(button);
  }
}

function itemButton(title, detail, action) {
  const button = document.createElement('button');
  const line = document.createElement('small');
  line.textContent = detail;
  button.append(title, line);
  button.onclick = action;
  return button;
}

function information(row) {
  const dose = row.manual_dose_g ?? row.actual_dose_weight;
  const weight = row.manual_yield_g ?? row.actual_yield;
  return [date(row.shot_timestamp), row.lot, row.profile_display, fmt(row.duration_seconds, ' s'),
    fmt(dose, ' g') + ' → ' + fmt(weight, ' g'), dose > 0 && weight > 0 && '1∶' + fmt(weight / dose, '', 2)].filter(Boolean).join(' · ');
}

function renderComparison(data, view, other) {
  const { comparison } = data;
  $('#goldScores').textContent = '相似度 ' + comparison.similarity + '%';
  $('#goldStatus').textContent = '同批同方 · 最近收藏 ' + date(other.shot_timestamp) + ' · 共同时间 ' + comparison.seconds
    + ' s · ' + data.count + ' 杯参考' + (data.count < 3 ? '，满 3 杯显示区间' : '');
  $('.chart').hidden = $('#reproduce').hidden = false;
  showCurve(view, other, data.band, '黄金杯');
  showComparison(view, other);
  const errors = $('#phaseErrors');
  errors.replaceChildren();
  function row(values) {
    for (const text of values) {
      const cell = document.createElement('span');
      cell.textContent = text;
      errors.append(cell);
    }
  }
  const phases = comparison.phase_similarity;
  row(['指标', '全程', '预浸泡', '萃取段']);
  for (const [key, label] of [['pressure','压力 bar'], ['flow','流量 mL/s'], ['group_temperature','温度 °C'], ['weight','重量 g']]) {
    row([label, ...[comparison.metrics, comparison.phases.preinfusion, comparison.phases.pouring].map(data => fmt(data?.[key], '', 2))]);
  }
  const deltas = comparison.duration_delta_seconds;
  const delta = value => (value >= 0.005 ? '+' : '') + fmt(value, '', 2);
  row(['时长差 s', delta(deltas.duration), delta(deltas.preinfusion), delta(deltas.pouring)]);
  row(['相似度', fmt(comparison.similarity, '%'), fmt(phases.preinfusion, '%'), fmt(phases.pouring, '%')]);
  const labels = { pressure: '压力', flow: '流量', group_temperature: '温度', weight: '重量' };
  $('#channels').textContent = Object.entries(comparison.channels).map(([key, value]) => labels[key] + ' ' + value + '%').join(' · ');
}

export function createLab({ request, reviewUrl, writeReview, selectShot, refresh, ready, notify, palate }) {
  const queue = $('#queue');
  const quick = $('#quick');
  const library = $('#library');
  const beanForm = $('#beanForm');
  const quickForm = $('#quickForm');
  const seen = new Set();
  let book, quickShot, copiedSetup, quickRating, oldPreference, busy = false;
  let goldenRequest = 0, queueRequest = 0, refreshRequest = 0;
  for (const button of document.querySelectorAll('[data-close]')) button.onclick = () => button.closest('dialog').close();
  for (const dialog of [quick, library]) dialog.oncancel = event => { if (busy) event.preventDefault(); };

  function lockForm(form, value) {
    busy = value;
    form.closest('dialog').inert = value;
  }

  async function queueView(kind) {
    if (!ready()) return;
    const token = ++queueRequest;
    const scan = kind === 'diagnostics';
    $('#queueTitle').textContent = scan ? '历史异常诊断' : '待品饮';
    $('#queueSummary').textContent = scan ? '正在分析历史曲线…' : '正在读取…';
    const list = $('#queueItems');
    list.replaceChildren();
    queue.showModal();
    try {
      const result = await request('/api/v1/' + kind);
      if (!queue.open || token !== queueRequest) return;
      $('#queueSummary').textContent = scan
        ? '共 ' + result.total + ' 杯 · 需关注 ' + result.attention + ' 杯 · 基线不足 ' + result.collecting + ' 杯 · 跳过 ' + result.skipped + ' 杯。下方列出有提示的记录。'
        : result.items.length ? result.items.length + ' 杯待品饮，选择一杯记录口感。' : '已完成全部可用品饮。';
      for (const row of result.items) {
        const title = scan ? statuses[row.status] + ' · ' + date(row.shot_timestamp) : row.lot || row.coffee || row.profile_display;
        const detail = scan ? row.profile + ' · ' + row.events.map(describe).join('；') : information(row);
        list.append(itemButton(title, detail, () => {
          queue.close();
          if (scan) selectShot(row.source_shot_id, result.source_instance);
          else openQuick(row.source_shot_id, result.source_instance);
        }));
      }
    } catch (error) { if (token === queueRequest) $('#queueSummary').textContent = error.message; }
  }
  $('#scan').onclick = () => queueView('diagnostics');
  $('#inbox').onclick = () => queueView('tastings');

  function fillLots(data) {
    book = data;
    $('#lots').replaceChildren(...book.batches.map(bean => new Option(bean.name, bean.batch)));
  }

  async function refreshTools(prompt) {
    const token = ++refreshRequest;
    const [data, queueData] = await Promise.all([request('/api/v1/beans'), request('/api/v1/tastings')]);
    if (token !== refreshRequest || data.source_instance !== queueData.source_instance) return;
    if (!library.open) fillLots(data);
    $('#inbox span').textContent = queueData.items.length || '';
    if (!prompt || !ready() || document.hidden || document.querySelector('dialog[open]')) return;
    const item = queueData.items.find(row => {
      const age = Date.now() - Date.parse(row.shot_timestamp);
      return row.version === 0 && age >= -60000 && age <= 1800000 && !seen.has(row.current_revision_id);
    });
    if (item) await openQuick(item.source_shot_id, queueData.source_instance);
  }

  function clearOldPreference() {
    oldPreference = undefined;
    $('#quickOldPreference').hidden = true;
  }
  $('#quickOldPreference button').onclick = clearOldPreference;

  function choices(parent, values, selected, multiple = false) {
    const group = $(parent);
    group.replaceChildren();
    for (const [key, title] of Object.entries(values)) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = title;
      button.dataset.value = key;
      button.setAttribute('aria-pressed', multiple ? selected?.includes(key) || false : key === String(selected));
      button.onclick = () => {
        const active = button.getAttribute('aria-pressed') === 'true';
        if (!multiple) for (const option of group.children) option.setAttribute('aria-pressed', false);
        button.setAttribute('aria-pressed', !active);
        if (parent === '#quickScores') quickRating = active ? null : Number(key);
        if (parent === '#quickPreference') clearOldPreference();
        quickStatus();
      };
      group.append(button);
    }
  }

  function quickStatus() {
    $('#quickValue').textContent = quickRating == null ? '未评分' : quickRating + ' / 10';
    $('#saveQuick').disabled = quickRating == null && !$('#quickSatisfaction [aria-pressed=true]');
  }

  function quickValues() {
    const selected = group => Array.from($(group).querySelectorAll('[aria-pressed=true]'), button => button.dataset.value);
    const [repeat] = selected('#quickRepeat');
    const draft = { ...quickShot.review, state: 'accepted' };
    if (quickRating != null) draft.rating = quickRating;
    else delete draft.rating;
    for (const [field, selector] of [['satisfaction', '#quickSatisfaction'], ['next_action', '#quickNext']]) {
      const [choice] = selected(selector);
      if (choice) draft[field] = choice;
      else delete draft[field];
    }
    const [preference] = selected('#quickPreference');
    for (const key of comparisonKeys) delete draft[key];
    Object.assign(draft, oldPreference || preferenceFields(preference, quickShot.session.previous));
    const taste = selected('#quickPalate');
    if (taste.length) draft.palate = taste;
    else delete draft.palate;
    if (repeat != null) draft.repeat = repeat === 'true';
    else delete draft.repeat;
    for (const [key, value] of new FormData(quickForm)) {
      if (value.trim()) draft[key] = key === 'dose_g' ? Number(value) : value.trim();
      else delete draft[key];
    }
    omitGrinderDefaults(quickForm, quickShot.bean, draft);
    return draft;
  }

  function showQuick(view, review, copy) {
    quickShot = view;
    quickRating = review.rating;
    copiedSetup = copy;
    seen.add(view.current_revision_id);
    $('#quickInfo span').textContent = information({ ...view, ...view.metrics, lot: view.bean.name || view.bean.batch });
    const { previous, position, count } = view.session;
    const events = Object.values(view.checkup).flatMap(item => item.events || []);
    $('#quickCheck').textContent = [position && '会话第 ' + position + ' / ' + count + ' 杯',
      events.length ? '体检提示 · ' + describe(events[0]) : '压力 ' + fmt(view.checkup.pressure?.value, ' bar')
        + ' · 流量 ' + fmt(view.checkup.flow?.value, ' mL/s', 2)].filter(Boolean).join(' · ');
    choices('#quickSatisfaction', satisfaction, review.satisfaction);
    choices('#quickNext', nextActions, review.next_action);
    oldPreference = stalePreference(review, previous);
    $('#quickOldPreference').hidden = !oldPreference;
    if (oldPreference) $('#quickOldPreference span').textContent = staleLabel(oldPreference);
    $('#quickCompare').hidden = !previous;
    $('#quickCompare small').textContent = previousLabel(previous);
    choices('#quickPreference', preferences, matchesPrevious(review, previous) ? review.preference : null);
    $('#quickError').hidden = $('#retryQuick').hidden = true;
    choices('#quickScores', Array.from({ length: 11 }, (_, i) => i), review.rating);
    choices('#quickPalate', palate, review.palate, true);
    choices('#quickRepeat', { true: '愿意', false: '不愿意' }, review.repeat);
    for (const input of quickForm.querySelectorAll('input')) {
      input.value = review[input.name] ?? '';
      input.placeholder = view.bean[input.name === 'coffee_batch' ? 'batch' : input.name] || '未记录';
    }
    setupGrinder(quickForm, view.bean);
    $('#quickMore').open = !!copy || review.rating != null;
    setupButton($('#quickSetup'), quickForm, view, applied => {
      copiedSetup = applied;
      $('#quickMore').open = true;
    });
    quickStatus();
  }

  async function openQuick(id, source, linked) {
    if (busy || !ready()) return;
    busy = true;
    try {
      const view = linked || await request(reviewUrl(id));
      if (!ready() || document.querySelector('dialog[open]')) return;
      if (view.source_instance !== source || view.source_shot_id !== id || !view.bean.eligible || tastingLabel(view.review)) {
        throw new Error('这杯已更新，请刷新待品饮列表。');
      }
      showQuick(view, view.review || {});
      quick.showModal();
      return true;
    } catch (error) { notify(error.message); }
    finally { busy = false; }
  }

  $('#retryQuick').onclick = async () => {
    const draft = quickValues();
    lockForm(quickForm, true);
    try {
      const next = await request(reviewUrl(quickShot.source_shot_id));
      if (next.source_instance !== quickShot.source_instance || !next.bean.eligible) throw new Error('当前记录已不可用，请稍后核对。');
      const stale = discardStaleSetup(copiedSetup, draft, next);
      const changed = draft.preference && !matchesPrevious(draft, next.session.previous);
      const merged = mergeFeedback(quickShot.review || {}, draft, next);
      showQuick(next, merged, stale ? undefined : copiedSetup);
      $('#quickError').hidden = false;
      $('#quickError').textContent = (changed ? '上一杯已变化，请重新核对偏好。' : '')
        + (stale ? '已移除过期的会话建议。' : '') + '已加载最新版，请核对再保存。';
    } catch (error) { $('#quickError').textContent = error.message; }
    finally { lockForm(quickForm, false); }
  };

  quickForm.onsubmit = async event => {
    event.preventDefault();
    if (busy || $('#saveQuick').disabled) return;
    lockForm(quickForm, true);
    try {
      await writeReview(quickShot, quickValues(), copiedSetup?.token);
      quick.close();
      notify('品饮反馈已保存');
      await refresh(quickShot.source_shot_id);
    } catch (error) {
      $('#quickError').hidden = false;
      $('#quickError').textContent = error instanceof TypeError ? '连接中断，草稿已保留。恢复连接后请重试。' : error.message;
      $('#retryQuick').hidden = error.code !== 'review_conflict';
    } finally { lockForm(quickForm, false); }
  };

  function loadBean(record) {
    beanForm.reset();
    $('#beanError').hidden = true;
    const fields = beanForm.elements;
    for (const input of beanForm.querySelectorAll('input')) {
      if (input.type !== 'checkbox') input.value = record?.[input.name] ?? '';
    }
    fields.batch.readOnly = !!record?.batch;
    fields.active.checked = record ? book.active === record.batch : !book.active;
    const hint = $('#beanSource');
    hint.hidden = !record?.decaid && !record?.dial;
    hint.textContent = record?.dial ? '豆袋名来自 AI 调豆助手。填写批次编号后可保存到本地。'
      : record?.batch ? '已从 Decaid 同步。保存后优先使用本地档案。'
      : '这款豆子还没有批次。可在皮肤中添加批次后同步，也可在此填写编号保存到本地。';
    $('#saveBean').textContent = (record?.decaid || record?.dial) ? '保存到本地' : record?.batch ? '保存修改' : '保存档案';
    const stats = $('#beanStats');
    stats.replaceChildren();
    if (!record?.batch) return;
    const heading = document.createElement('h2');
    const today = date(new Date().toISOString()).slice(0, 10);
    const currentAge = record.roast_date && (Date.parse(today) - Date.parse(record.roast_date)) / 86400000;
    heading.textContent = '萃取 ' + record.count + ' 杯 · 评分 ' + record.rated + ' 杯'
      + (Number.isFinite(currentAge) && currentAge >= 0 ? ' · 当前豆龄 ' + currentAge + ' 天' : '');
    stats.append(heading);
    if (record.best) {
      const best = record.best;
      stats.append(itemButton('最高评分 ' + best.rating + ' 分 · ' + best.profile,
        [best.grinder, best.grind_setting && '刻度 ' + best.grind_setting, fmt(best.dose, ' g') + ' → ' + fmt(best.yield_g, ' g'),
          fmt(best.duration_seconds, ' s')].filter(Boolean).join(' · '), () => visit(best)));
    }
    function summary(heading, groups, unit = '') {
      if (!groups.length) return;
      const title = document.createElement('p');
      title.textContent = heading + ' · 各项满 5 杯显示常用刻度、时长和评分中位数';
      stats.append(title);
      for (const group of groups) {
        const row = document.createElement('div');
        row.className = 'ageRow';
        row.textContent = group.label + unit + ' · ' + group.count + ' 杯';
        const value = document.createElement('b');
        value.textContent = [group.common_setting && '刻度 ' + group.common_setting,
          fmt(group.duration_seconds, ' s'), fmt(group.rating, ' 分')].filter(Boolean).join(' / ');
        row.append(value);
        stats.append(row);
      }
    }
    summary('豆龄', record.ages, ' 天');
    summary('配方与目标', record.profiles);
    const related = book.batches.filter(bean => bean.name === record.name && bean.roaster === record.roaster);
    if (related.length > 1) summary('同款不同批次', related.map(bean => ({ ...bean, label: bean.batch })));
    const list = document.createElement('div');
    list.className = 'labList';
    for (const item of record.items) {
      const line = [date(item.shot_timestamp), item.age != null && '第 ' + item.age + ' 天', item.grind_setting && '刻度 ' + item.grind_setting,
        fmt(item.duration_seconds, ' s'), fmt(item.rating, ' 分')].filter(Boolean).join(' · ');
      list.append(itemButton((item.golden ? '黄金 · ' : '') + item.profile, line, () => visit(item)));
    }
    stats.append(list);
    function visit(item) {
      library.close();
      selectShot(item.source_shot_id, book.source_instance);
    }
  }

  const lotSelect = $('#lotSelect');
  function selectLot() {
    const index = lotSelect.selectedIndex;
    const template = book.unbatched?.[index - book.batches.length];
    loadBean(template ? { ...template, decaid: !template.dial } : book.batches[index]);
  }

  function renderBook(data, preferred) {
    fillLots(data);
    const batches = data.batches.map(bean => new Option(
      [bean.decaid && 'Decaid', bean.name, bean.roast_date, bean.batch].filter(Boolean).join(' · '), bean.batch));
    const templates = (data.unbatched || []).map(bean => new Option(
      [bean.dial ? 'AI 调豆助手' : 'Decaid', bean.name, bean.roaster, '未建批次'].filter(Boolean).join(' · '), ''));
    lotSelect.replaceChildren(...batches, ...templates, new Option('新建批次', ''));
    if (preferred || data.active) lotSelect.value = preferred || data.active;
    else lotSelect.selectedIndex = 0;
    $('#activeLot').textContent = data.active ? '当前批次 · ' + data.active : '尚未启用自动关联';
    selectLot();
  }

  function newLot(name) {
    lotSelect.selectedIndex = lotSelect.options.length - 1;
    loadBean(name ? { name } : undefined);
    beanForm.elements.batch.focus();
  }
  const resetImport = setupDialImport($, library, 'bean', newLot);
  $('#beans').onclick = async () => {
    if (!ready()) return;
    try {
      const data = await request('/api/v1/beans');
      if (!ready()) return;
      resetImport();
      renderBook(data);
      library.showModal();
    } catch (error) { notify(error.message); }
  };
  lotSelect.onchange = selectLot;
  $('#addLot').onclick = () => newLot();
  beanForm.onsubmit = async event => {
    event.preventDefault();
    if (busy) return;
    const record = {};
    for (const input of beanForm.querySelectorAll('input:not([type=checkbox])')) {
      if (input.value.trim()) record[input.name] = input.type === 'number' ? input.valueAsNumber : input.value.trim();
    }
    const active = beanForm.elements.active.checked ? record.batch : (book.active === record.batch ? null : book.active);
    const error = $('#beanError');
    if (!beanForm.elements.batch.readOnly && book.batches.some(item => item.batch === record.batch)) {
      error.hidden = false;
      error.textContent = '该批次已存在，请从上方选择后修改。';
      return;
    }
    lockForm(beanForm, true);
    try {
      const data = await request('/api/v1/beans', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ batch: record, active, source_instance: book.source_instance, expected_version: book.version }) });
      renderBook(data, record.batch);
      $('#activeLot').textContent = '已保存 · ' + $('#activeLot').textContent;
      await refresh();
    } catch (problem) {
      error.hidden = false;
      error.textContent = problem.code === 'review_conflict' ? '其他窗口已修改档案，请重新打开后核对。' : problem.message;
    } finally { lockForm(beanForm, false); }
  };

  async function drawGolden(view) {
    const token = ++goldenRequest;
    const current = () => token === goldenRequest && !$('#detail').hidden && !$('#golden').hidden
      && $('#golden').dataset.revision === String(view.current_revision_id);
    const status = $('#goldStatus');
    status.textContent = '正在匹配同批次的黄金曲线…';
    $('#goldScores').textContent = '';
    try {
      const data = await request('/api/v1/source-shots/' + encodeURIComponent(view.source_shot_id) + '/golden');
      if (!current()) return;
      if (data.source_instance !== view.source_instance || data.current_revision_id !== view.current_revision_id || data.version !== view.version) {
        throw new Error('记录已更新，请刷新。');
      }
      status.textContent = reasons[data.status] || '';
      if (data.reference) {
        const other = await request(reviewUrl(data.reference.source_shot_id));
        if (!current()) return;
        if (other.source_instance !== view.source_instance || other.current_revision_id !== data.reference.current_revision_id
            || other.version !== data.reference.version) throw new Error('黄金萃取已更新，请刷新。');
        renderComparison(data, view, other);
      } else if (data.status === 'reference') {
        $('.chart').hidden = false;
        showCurve(view);
      }
      $('#nearby').hidden = !data.nearest.length;
      const list = $('#nearby div');
      list.replaceChildren();
      for (const item of data.nearest) {
        list.append(itemButton(date(item.shot_timestamp) + ' · ' + item.similarity + '%', '查看本杯与黄金萃取的对比',
          () => selectShot(item.source_shot_id, view.source_instance, 'golden')));
      }
    } catch (error) { if (current()) status.textContent = error.message; }
  }

  return { refreshTools, drawGolden, openQuick };
}
