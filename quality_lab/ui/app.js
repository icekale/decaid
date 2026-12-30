import { focusInterval, showCurve } from './chart.js';
import { checkComparison, createReport } from './report.js';
import { showStats, showComparison } from './stats.js';
import { adviceCopy, date, doseLabels, fmt, percent, predictionCopy } from './findings.js';
import { answer } from './assistant.js';
import { createLab, describe, showDiagnostics, statuses as diagnosticStatuses } from './lab.js';
import { createWorkspace } from './workspace.js';
import { parseDeepLink } from './deeplink.js';
import { createCoach } from './coach.js';
import { createGrinderPicker, setupGrinder, omitGrinderDefaults, applySetup } from './grinders.js';
import { satisfaction, palate, nextActions, preferences, preferenceFields, previousLabel, matchesPrevious, stalePreference, staleLabel,
  mergeFeedback, tastingLabel, setupButton, discardStaleSetup, comparisonKeys } from './feedback.js';

const $ = selector => document.querySelector(selector);
const form = $('#review');
const filters = $('#filters');
const statuses = { pending: '未标注', accepted: '已标注', excluded: '已排除', stale: '待复核' };
const stops = new Map([
  ['targetWeight', '达到目标重量'], ['targetVolume', '达到目标体积'], ['apiStop', '接口停止'],
  ['appStop', '应用停止'], ['machineEnded', '机器结束'], ['error', '异常停止'],
]);
const sensory = { sweetness: '甜感', acidity: '酸度', bitterness: '苦感', body: '醇厚度', balance: '平衡感', finish: '余韵' };
const measures = { dose_g: '粉量 g', yield_g: '液重 g', tds: 'TDS %', ey: 'EY %' };
const tags = {
  palate,
  flavors: { citrus: '柑橘', berry: '莓果', stone_fruit: '核果', floral: '花香', caramel: '焦糖', chocolate: '巧克力', nut: '坚果', spice: '香料', fermented: '发酵', roasted: '烘烤' },
  observations: { spray: '喷溅', channeling: '通道效应', uneven: '出液不均', fast: '过快', slow: '过慢', blonding: '泛白', stalled: '堵塞' },
  issues: { sensor: '传感器异常', timing: '采样中断', scale: '秤异常', profile: '偏离配方', interrupted: '萃取中断', other: '其他' },
};
let page, view, noticeTimer, searchTimer;
let copiedSetup, oldPreference;
let query = '';
let busy = false;
let filtersPending = false;
let syncing = false;
let dirty = false;
let autoSync = false;
let historyVersion;
let mode = 'detail';
let lastTopic;
let pinnedId, pickerRequest, pickerTimer;
let comparisonRequest = 0;
let pendingLink;
let openingLink = false;
const limit = 30;
const reviewUrl = id => '/api/v1/source-shots/' + encodeURIComponent(id) + '/review';
const detailUrl = id => reviewUrl(id) + '?include_deleted=true&window=' + $('#window').value
  + '&accepted_only=' + $('#acceptedOnly').checked;
const stamp = iso => new Date(iso).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
const idx = () => page.items.findIndex(item => item.source_shot_id === view?.source_shot_id);

function element(tag, text, className) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (className) el.className = className;
  return el;
}

function status(row) {
  return element('span', row.soft_deleted_at ? '源端已删除' : statuses[row.state], 'state ' + row.state);
}

function notify(message) {
  clearTimeout(noticeTimer);
  $('#notice').textContent = message;
  $('#notice').hidden = false;
  noticeTimer = setTimeout(() => $('#notice').hidden = true, 4000);
}

async function request(path, options) {
  const response = await fetch(path, options);
  const payload = await response.json();
  if (response.ok) return payload;
  const messages = {
    source_unavailable: '无法连接 Decaid，请检查服务和地址。',
    sync_in_progress: '同步或写入正在进行，请稍后重试。',
    review_conflict: '其他窗口或同步已更新这杯记录，草稿已保留。',
    database_busy: '同步正在写入，草稿已保留，请稍后重试。',
    storage_error: '同步暂存失败，请检查磁盘空间后重试。',
    shot_not_found: '记录已从源端移除，请刷新历史。',
    invalid_review: '标注格式有误，请检查各项数值。',
    sync_not_configured: '未找到唯一的 Decaid 服务，请检查局域网网段设置。',
    discovery_not_configured: '未配置局域网发现网段。',
  };
  const code = payload.error?.code;
  throw Object.assign(new Error(messages[code] || payload.error?.message || '请求失败'), { code });
}

async function health() {
  const info = await request('/health');
  document.documentElement.dataset.timezone = info.timezone;
  const discovery = info.discovery;
  const incremental = info.incremental_sync;
  autoSync = !!incremental;
  $('#source').textContent = discovery?.status === 'selected'
    ? '自动发现 · ' + (discovery.selected_url || info.source_instance)
    : info.source_instance;
  $('#sync').disabled = !info.sync_configured || syncing;
  $('#sync').lastChild.textContent = autoSync ? '全量同步' : discovery?.status === 'selected' ? '发现并同步' : '同步历史';
  const last = info.last_sync;
  const held = last?.summary?.held_deletions;
  $('#held').hidden = !held || !info.sync_configured;
  if (held) {
    $('#held').textContent = held + ' 杯从源端消失 · 核对同步';
    $('#held').onclick = () => {
      if (confirm('本次同步有 ' + held + ' 杯缺失。已暂停整批更新。请核对 Decaid 来源。确认后重新同步，仍缺失的这批记录将在本地隐藏，可通过“含源端已删除”查看。')) {
        sync(last.summary.deletion_token);
      }
    };
  }
  const prefix = { failed: '同步失败', partial: '部分同步', ok: '上次同步' };
  if (syncing) $('#lastSync').textContent = '同步中…';
  else if (discovery?.status === 'multiple') $('#lastSync').textContent = '发现多个 Decaid，请指定地址';
  else if (discovery?.status === 'none') $('#lastSync').textContent = '未发现 Decaid';
  else if (autoSync) {
    const labels = { waiting: '正在连接 Decaid…', failed: '连接失败，自动重试中', partial: '部分记录待重试' };
    $('#lastSync').textContent = labels[incremental.status] || '自动同步 · 每 ' + incremental.interval_seconds + ' 秒';
    $('#lastSync').title = incremental.checked_at ? '最近检查 ' + stamp(incremental.checked_at) : '';
  }
  else $('#lastSync').textContent = !info.sync_configured ? '离线浏览' : last ? prefix[last.status] + ' ' + stamp(last.updated_at) : '尚未同步';
  return JSON.stringify([info.source_instance, incremental?.changed_at, last?.updated_at]);
}

async function watchHistory() {
  if (document.hidden || syncing || busy || openingLink || $('dialog[open]')) return;
  const version = await health();
  if (version === historyVersion || syncing || busy || dirty || openingLink || $('dialog[open]') || filterParams() !== query) return;
  if (await refreshHistory()) {
    historyVersion = version;
    await Promise.all([updateInbox(true), hub.refresh()]);
  }
}

function empty(title, description, label, action) {
  $('#detail').hidden = $('#editor').hidden = true;
  $('#empty').hidden = false;
  $('#empty h1').textContent = title;
  $('#empty p').textContent = description;
  $('#empty button').textContent = label;
  $('#empty button').hidden = !label;
  $('#empty button').onclick = action;
}

function drawList() {
  $('#total').textContent = (query ? '筛选结果 ' : '') + page.total + ' 杯' + (query ? '' : ' · 已审 ' + page.reviewed);
  $('#page').textContent = page.total ? (page.offset + 1) + ' – ' + (page.offset + page.items.length) + ' / ' + page.total : '0 杯';
  $('#back').disabled = page.offset === 0;
  $('#forward').disabled = page.offset + limit >= page.total;
  const list = $('#shots');
  list.replaceChildren();
  page.items.forEach((row, index) => {
    const button = element('button');
    button.onclick = () => navigate(page.offset + index);
    button.setAttribute('aria-current', row.source_shot_id === view?.source_shot_id);
    const meta = element('div', null, 'bar');
    meta.append(element('time', date(row.shot_timestamp)), status(row));
    const bottom = element('div', null, 'bar');
    const weights = fmt(row.actual_dose_weight, 'g') + ' → ' + fmt(row.actual_yield, 'g');
    bottom.append(element('span', weights + '  ·  ' + fmt(row.duration_seconds, 's')));
    if (tastingLabel(row)) bottom.append(element('strong', tastingLabel(row)));
    button.title = row.profile_title || '';
    const coffee = row.bean_name || row.coffee || row.lot;
    button.append(meta, element('b', (row.golden ? '黄金 · ' : '') + (coffee || row.profile_display || row.source_shot_id)),
                  element('span', coffee ? row.profile_display || '配方未知' : row.roaster || ''), bottom);
    list.append(button);
  });
  const selected = list.querySelector('[aria-current=true]');
  if (selected) {
    const row = selected.getBoundingClientRect();
    const area = list.getBoundingClientRect();
    if (row.top < area.top || row.bottom > area.bottom) list.scrollTop += row.top - area.top;
    if (row.left < area.left || row.right > area.right) list.scrollLeft += row.left - area.left;
  }
}

function dataList(el, pairs) {
  el.replaceChildren();
  for (const [label, value] of pairs) el.append(element('dt', label), element('dd', value));
}

function drawDetail() {
  $('#empty').hidden = true;
  $('#detail').hidden = $('#editor').hidden = false;
  const { features: f, assessment: a, shot } = view;
  const context = shot.workflow?.context || {};
  const { grinder = view.bean.grinder, grind = view.bean.grind_setting } = view.advice.current || {};
  const original = shot.annotations || {};
  const position = page.offset + idx();
  $('#prev').disabled = position <= 0;
  $('#next').disabled = position >= page.total - 1;
  $('#stamp').textContent = date(view.shot_timestamp) + '   ·   第 ' + (position + 1) + ' / ' + page.total + ' 杯';
  const coffee = view.bean.name || context.coffeeName || view.bean.batch;
  $('#coffee').textContent = coffee || view.profile_display || '未命名萃取';
  $('#coffee').title = $('#context').title = view.profile_title || '';
  $('#context').textContent = [view.bean.roaster || context.coffeeRoaster, coffee && view.profile_display,
    view.bean.batch !== coffee && view.bean.batch, view.bean.age != null && '豆龄 ' + view.bean.age + ' 天', grinder,
    grind && '刻度 ' + grind].filter(Boolean).join('   /   ');
  $('#metrics').replaceChildren();
  for (const [label, value] of [
    ['萃取时长', fmt(f.duration_seconds, ' s')], [view.dose_matches_target ? '标注粉量 · 同目标' : '标注粉量', fmt(f.actual_dose_weight, ' g')],
    ['标注液重', fmt(f.actual_yield, ' g')], ['执行一致性', percent(a.process_consistency.subscore)],
  ]) {
    const metric = element('div');
    metric.append(element('small', label), element('strong', value));
    $('#metrics').append(metric);
  }
  drawWorkspace();
  $('#rule').textContent = a.rule_version;
  dataList($('#analysis'), [
    ['预浸泡 / 萃取', fmt(f.phases.preinfusion_seconds, ' s') + ' / ' + fmt(f.phases.pouring_seconds, ' s')],
    ['压力平均绝对偏差', fmt(a.profile_adherence.pressure.mae, ' bar', 2)],
    ['流量平均绝对偏差', fmt(a.profile_adherence.flow.mae, ' mL/s', 2)],
    ['目标值覆盖率', percent(a.process_consistency.coverage_ratio)],
    ['数据完整度', percent(a.data_completeness.score)],
    ['秤覆盖率', percent(f.scale.coverage_ratio)],
  ]);
  const issues = [...new Set([...f.issues, ...a.missing_data_reasons])];
  $('#issues').hidden = !issues.length;
  $('#issues summary').textContent = issues.length + ' 项数据提示';
  $('#issues p').textContent = issues.join(' · ');
  dataList($('#original'), [
    ['喜好评分', fmt(f.outcome.enjoyment)], ['TDS / EY', fmt(f.outcome.drink_tds, '%', 2) + ' / ' + fmt(f.outcome.drink_ey, '%', 2)],
    ['目标粉量 / 液重', fmt(f.targets.target_dose_weight.value, ' g') + ' / ' + fmt(f.targets.target_yield.value, ' g')],
    ['停止原因', stops.get(f.stop_reason.value) || f.stop_reason.value || '—'],
  ]);
  $('#originalNote').textContent = original.espressoNotes || '暂无原始备注';
  $('#extras').hidden = original.extras == null;
  $('#extras pre').textContent = JSON.stringify(original.extras, null, 2);
  $('#identity').textContent = 'Decaid 标注粉量可能来自目标值。执行一致性反映设定值跟踪情况。\n' + view.source_shot_id + ' · 源版本 ' + view.current_revision_id;
  drawReview();
}

function drawWorkspace(expected) {
  for (const button of $('#workspace').children) button.setAttribute('aria-pressed', button.dataset.mode === mode);
  $('#shotReport').hidden = mode !== 'report';
  if (mode === 'report') report.draw(view);
  coach.draw(view, mode);
  $('#stats').hidden = mode !== 'stats';
  $('#prediction').hidden = mode !== 'predict';
  $('#advice').hidden = mode !== 'adjust';
  $('#assistant').hidden = mode !== 'assistant';
  $('#comparison').hidden = mode !== 'compare';
  $('#golden').hidden = mode !== 'golden';
  $('#reproduce').hidden = $('#nearby').hidden = true;
  $('#diagnostics').hidden = mode !== 'detail';
  $('.info').hidden = $('#identity').hidden = mode !== 'detail';
  $('#metrics').hidden = mode !== 'detail';
  $('#openGolden').hidden = mode !== 'detail' || !view.golden_match;
  if (view.golden_match) {
    $('#openGolden').textContent = '与 ' + date(view.golden_match.shot_timestamp) + ' 的黄金萃取相似 ' + view.golden_match.similarity + '% · 查看曲线';
  }
  $('.chart').hidden = mode !== 'detail';
  $('#numbers').hidden = true;
  if (mode === 'detail') {
    showCurve(view);
    showDiagnostics(view.diagnostics);
  }
  if (mode === 'golden') {
    $('#golden').dataset.revision = view.current_revision_id;
    lab.drawGolden(view);
  }
  if (mode === 'stats') showStats(view);
  if (mode === 'predict') drawPrediction();
  if (mode === 'adjust') drawAdvice();
  if (mode === 'assistant') {
    $('#chatDraft').hidden = !dirty;
    if (!lastTopic) ask();
    const log = $('#conversation');
    log.scrollTop = log.scrollHeight;
  }
  if (mode === 'compare') {
    const id = pinnedId || view.baseline.shots.at(-1)?.source_shot_id;
    compare(id, expected);
  }
}

function chatBusy(value) {
  $('#question').disabled = $('#ask button').disabled = value;
  for (const button of $('#prompts').children) button.disabled = value;
}

function clearChat(keepMode = false) {
  coach.chat.clear();
  if (!keepMode) $('#cloudChat').checked = false;
  chatBusy(false);
  lastTopic = null;
  $('#question').value = '';
  $('#conversation').replaceChildren();
  $('#prompts').replaceChildren();
  $('#resetChat').hidden = true;
}

function showEvidence(reply) {
  if (reply.source === 'editor') {
    $('#editor').scrollIntoView({ block: 'nearest' });
    $('#rating').focus();
    return;
  }
  if (reply.source === 'beans') return $('#goBeans').click();
  if (['sessions', 'trials'].includes(reply.source)) return $('[data-page=' + reply.source + ']').click();
  if (reply.id) openComparison(reply.id, reply.expected);
  else {
    mode = reply.source;
    if (mode === 'report') report.select(reply.section || 'summary');
    drawWorkspace();
  }
  $('#workspace [aria-pressed=true]').focus();
  if (reply.interval) focusInterval(reply.interval);
  if (mode === 'report') $('#reportBody').scrollIntoView({ block: 'start' });
}

async function ask(question) {
  if (coach.chat.busy()) return;
  const log = $('#conversation');
  const turn = element('div');
  if (question) {
    turn.append(element('p', question, 'question'));
    $('#resetChat').hidden = false;
  }
  log.append(turn);
  if (log.childElementCount > 20) log.firstElementChild.remove();
  if (question && $('#cloudChat').checked) {
    const pending = element('p', '正在请求云端 AI…');
    turn.append(pending);
    log.scrollTop = log.scrollHeight;
    chatBusy(true);
    try {
      const response = await coach.ask(view, question);
      if (!response || !turn.isConnected) return;
      pending.replaceWith(element('small', '云端 AI · ' + response.model));
      turn.append(element('p', response.answer.text), coach.evidence(response.answer));
      log.scrollTop = log.scrollHeight;
      return;
    } catch (error) {
      if (!turn.isConnected) return;
      pending.textContent = error.message + ' 已切回本地分析。';
      $('#cloudChat').checked = false;
      coach.chat.clear();
      coach.privacy(view);
    } finally {
      if (turn.isConnected) chatBusy(false);
    }
  }
  const reply = answer(view, question || '这杯怎么样', lastTopic);
  lastTopic = reply.topic;
  turn.append(element('small', '本地分析'), element('p', reply.text));
  const labels = { adjust: '查看调参依据', detail: '查看萃取详情', stats: '查看统计与基线',
    editor: '打开本地标注', predict: '查看评分预测', compare: '对比参考杯' };
  const source = element('button', labels[reply.source], 'link');
  source.append($('#next svg').cloneNode(true));
  source.onclick = () => showEvidence(reply);
  turn.append(source);
  log.scrollTop = log.scrollHeight;
  const prompts = $('#prompts');
  prompts.replaceChildren();
  $('#prompts').hidden = $('#ask').hidden = reply.topic === 'blocked';
  if (reply.topic === 'blocked') return;
  const choices = new Map([
    ['adjust', '下一杯怎么调？'], ['previous', '和上一杯比？'], ['baseline', '跟平时比？'],
    ['weight', '粉液比是多少？'], ['predict', view.prediction.status === 'ready' ? '预测几分？' : '为什么没有预测分？'],
    ['favorite', '哪杯评分最高？'], ['record', '如何标注？'],
  ]);
  choices.delete(reply.topic);
  if (['predict', 'adjust', 'baseline'].includes(reply.topic)) choices.set('why', '为什么？');
  if (!view.baseline.shots.length) choices.delete('previous');
  if (!view.baseline.shots.some(row => row.metrics.rating != null)) choices.delete('favorite');
  for (const label of choices.values()) {
    const prompt = element('button', label);
    prompt.onclick = () => ask(label);
    prompts.append(prompt);
  }
}

$('#ask').onsubmit = event => {
  event.preventDefault();
  const input = $('#question');
  const question = input.value.trim();
  if (!question) return;
  ask(question);
  input.value = '';
  input.focus();
};
$('#resetChat').onclick = $('#cloudChat').onchange = () => {
  clearChat(true);
  coach.privacy(view);
  ask();
};

function drawAdvice() {
  const { current, reference, missing, status } = view.advice;
  const { title, detail, names, pairs } = adviceCopy(view.advice);
  $('#draftNote').hidden = !dirty;
  $('#settings').hidden = !current;
  $('#method').hidden = !current;
  $('#evidence').hidden = !pairs;
  $('#basis').textContent = pairs ? '历史对照' : current ? '本杯记录' : '';
  $('#action').textContent = title;
  $('#why').textContent = detail;
  if (pairs) {
    dataList($('#evidence dl'), pairs);
    $('#evidence p').textContent = '本次比较了 ' + view.advice.candidates + ' 组其他设置，已校正多组比较带来的误报风险。';
    $('#compareTrial').textContent = '对比参考杯 · ' + date(reference.shot_timestamp) + ' · ' + fmt(reference.rating, ' 分');
    $('#compareTrial').onclick = () => openComparison(reference.source_shot_id);
  }
  if (!current) return;
  const temps = current.temperatures.map(n => fmt(n, '', 2));
  const profile = new Set(temps).size === 1 ? temps[0] : temps.join(' → ');
  dataList($('#settings dl'), [
    ['豆名或批次', current.batch || '—'], ['磨豆机', current.grinder || '—'], ['研磨刻度', current.grind || '—'],
    [doseLabels[current.dose_source], fmt(current.dose, ' g', 2)],
    ['配方温度', profile ? profile + ' °C' : '—'], ['目标液重', fmt(current.target_yield, ' g')],
    [current.yield_source === 'manual' ? '实测液重' : '标注液重', fmt(current.yield_g, ' g')],
  ]);
  $('#gapsInSetup').textContent = names && status !== 'missing' ? '补齐' + names + '后可匹配历史对照。' : '';
  if (missing.includes('temperature') || missing.includes('target_yield')) {
    $('#gapsInSetup').textContent += '配方温度和目标液重取自 Decaid 的配方与工作流。';
  }
}

$('#editSetup').onclick = () => {
  $('#setupFields').open = true;
  $('#setupFields').scrollIntoView({ block: 'center' });
  form.elements.coffee_batch.focus({ preventScroll: true });
};

function openComparison(id, expected) {
  pinnedId = id;
  mode = 'compare';
  drawWorkspace(expected);
}

function drawPrediction() {
  const { status, samples, minimum, earlier, stale, validation, neighbors } = view.prediction;
  const [title, detail] = predictionCopy(view.prediction);
  const rating = view.review?.rating;
  $('#savedRating').textContent = rating == null ? '' : '已保存评分 ' + fmt(rating, ' 分');
  $('#estimate').textContent = title;
  $('#reason').textContent = detail;
  $('#pool').hidden = !['collecting', 'uniform', 'validating', 'weak', 'distant', 'ready'].includes(status);
  $('#sampleCount').textContent = samples < minimum ? samples + ' / ' + minimum + ' 杯' : samples + ' 杯';
  const progress = $('#pool progress');
  progress.hidden = samples >= minimum;
  progress.max = minimum;
  progress.value = samples;
  let note = '较早的同配方记录 ' + earlier + ' 杯，其中可用评分 ' + samples + ' 杯。';
  if (stale) note += '其中 ' + stale + ' 杯评分待复核。';
  if (earlier < minimum) note += '请继续为这个配方积累评分，供之后的萃取使用。';
  $('#sampleNote').textContent = note;
  $('#validation').hidden = !validation;
  if (validation) {
    $('#validation small').textContent = '验证 ' + validation.count + ' / ' + validation.window + ' 杯';
    dataList($('#validation dl'), [
      ['模型平均绝对误差', fmt(validation.mae, ' 分', 2)],
      ['历史中位数平均绝对误差', fmt(validation.median_mae, ' 分', 2)],
      ['模型误差更小', validation.wins + ' 杯'],
    ]);
  }
  $('#neighbors').hidden = !neighbors.length;
  const list = $('#neighbors > div');
  list.replaceChildren();
  for (const neighbor of neighbors) {
    const button = element('button', null, 'bar');
    button.append(element('time', date(neighbor.shot_timestamp)), element('strong', fmt(neighbor.rating, ' 分')), element('span', '对比'));
    button.onclick = () => openComparison(neighbor.source_shot_id);
    list.append(button);
  }
}

async function compare(id, expected) {
  const generation = ++comparisonRequest;
  const selected = view;
  const label = $('#reference');
  label.title = '';
  if (!id || id === selected.source_shot_id) {
    label.textContent = '从历史中选择另一杯，查看曲线与指标差异。';
    return;
  }
  label.textContent = '正在读取对比杯…';
  try {
    const [other, current] = await Promise.all([
      request(reviewUrl(id)), expected ? request(reviewUrl(selected.source_shot_id)) : selected,
    ]);
    if (generation !== comparisonRequest || view !== selected || mode !== 'compare') return;
    checkComparison(selected, current, expected, other);
    const selection = view.baseline.accepted_only ? '同配方最近纳入的一杯' : '同配方上一次有效萃取';
    label.textContent = [date(other.shot_timestamp), other.shot.workflow?.context?.coffeeName,
      other.profile_display, !pinnedId && selection].filter(Boolean).join(' · ');
    label.title = other.profile_title || '';
    $('.chart').hidden = false;
    showCurve(view, other);
    showComparison(view, other);
  } catch (error) {
    if (generation !== comparisonRequest || view !== selected || mode !== 'compare') return;
    pinnedId = null;
    label.textContent = error.message + ' 请重新选择对比杯。';
  }
}

async function listCandidates(offset = 0) {
  pickerRequest?.abort();
  const controller = pickerRequest = new AbortController();
  const size = 10;
  const params = new URLSearchParams({ q: $('#findShot').value, limit: size, offset });
  const list = $('#candidates');
  list.replaceChildren();
  $('#pickerPage').textContent = '读取中…';
  $('#earlierPage').disabled = $('#laterPage').disabled = true;
  try {
    const result = await request('/api/v1/history?' + params, { signal: controller.signal });
    if (controller.signal.aborted) return;
    if (result.source_instance !== view.source_instance) throw new Error('来源已变更，请刷新。');
    for (const row of result.items) {
      const button = element('button');
      button.disabled = row.source_shot_id === view.source_shot_id;
      const name = [row.coffee, row.profile_display].filter(Boolean).join(' · ') || '未命名萃取';
      button.append(element('b', name), element('small', [date(row.shot_timestamp),
        fmt(row.actual_yield, ' g'), fmt(row.duration_seconds, ' s'), button.disabled && '本杯'].filter(Boolean).join(' · ')));
      button.title = row.profile_title || '';
      button.onclick = () => {
        pinnedId = row.source_shot_id;
        $('#picker').close();
        drawWorkspace();
      };
      list.append(button);
    }
    $('#pickerPage').textContent = result.total ? (offset + 1) + ' – ' + (offset + result.items.length) + ' / ' + result.total : '没有匹配的记录';
    $('#earlierPage').disabled = offset === 0;
    $('#laterPage').disabled = offset + size >= result.total;
    $('#earlierPage').onclick = () => listCandidates(offset - size);
    $('#laterPage').onclick = () => listCandidates(offset + size);
    list.scrollTop = 0;
  } catch (error) {
    if (!controller.signal.aborted) $('#pickerPage').textContent = error.message;
  }
}

async function changeScope() {
  lock(true);
  try {
    const next = await request(detailUrl(view.source_shot_id));
    if (next.source_instance !== view.source_instance || next.current_revision_id !== view.current_revision_id
        || next.version !== view.version) throw new Error('这杯记录已更新，请刷新后查看基线。');
    view.baseline = next.baseline;
    view.prediction = next.prediction;
    view.advice = next.advice;
    clearChat();
    showStats(view);
  } catch (error) {
    $('#window').value = view.baseline.window;
    $('#acceptedOnly').checked = view.baseline.accepted_only;
    notify(error.message);
  } finally {
    lock(false);
  }
}

for (const button of $('#workspace').children) {
  button.onclick = () => {
    mode = button.dataset.mode;
    drawWorkspace();
  };
}
$('#window').onchange = $('#acceptedOnly').onchange = changeScope;
$('#choose').onclick = () => {
  $('#findShot').value = '';
  $('#picker').showModal();
  listCandidates();
};
$('#findShot').oninput = () => {
  clearTimeout(pickerTimer);
  pickerRequest?.abort();
  $('#candidates').replaceChildren();
  $('#earlierPage').disabled = $('#laterPage').disabled = true;
  $('#pickerPage').textContent = '搜索中…';
  pickerTimer = setTimeout(listCandidates, 250);
};
$('#closePicker').onclick = () => $('#picker').close();
$('#picker').onclose = () => {
  clearTimeout(pickerTimer);
  pickerRequest?.abort();
};

function choices(parent, key, options, multi = false) {
  for (const [value, label] of Object.entries(options)) {
    const button = element('button', label);
    button.type = 'button';
    button.dataset.key = key;
    button.dataset.value = value;
    button.onclick = () => {
      const selected = button.getAttribute('aria-pressed') === 'true';
      if (!multi) {
        for (const sibling of parent.children) sibling.setAttribute('aria-pressed', false);
      }
      button.setAttribute('aria-pressed', key === 'state' || !selected);
      if (key === 'rating') $('#rating').value = selected ? '' : value;
      if (key === 'preference') clearOldPreference();
      if (key === 'state') allowSave(true);
      markDirty();
    };
    parent.append(button);
  }
}

function clearOldPreference() {
  oldPreference = undefined;
  $('#oldPreference').hidden = true;
  $('#previousChoice').hidden = !view.session.previous;
}

function buildEditor() {
  choices($('#satisfaction'), 'satisfaction', satisfaction);
  choices($('#nextAction'), 'next_action', nextActions);
  choices($('#preference'), 'preference', preferences);
  $('#oldPreference button').onclick = () => { clearOldPreference(); markDirty(); };
  choices($('#palate'), 'palate', tags.palate, true);
  choices($('#decision'), 'state', { accepted: '纳入分析', excluded: '排除样本' });
  choices($('#repeat'), 'repeat', { true: '愿意', false: '不愿意' });
  choices($('#scores'), 'rating', Array.from({ length: 11 }, (_, i) => i));
  for (const [key, label] of Object.entries(sensory)) {
    const row = element('div', null, 'bar');
    const buttons = element('div', null, 'options');
    choices(buttons, key, { 1: 1, 2: 2, 3: 3, 4: 4, 5: 5 });
    row.append(element('span', label), buttons);
    $('#sensory').append(row);
  }
  for (const [key, label] of Object.entries({ flavors: '风味', observations: '萃取观察', issues: '数据问题' })) {
    const buttons = element('div', null, 'options tags');
    choices(buttons, key, tags[key], true);
    $(key === 'issues' ? '#qa' : '#tasting').append(element('b', label), buttons);
  }
  for (const [key, label] of Object.entries(measures)) {
    const wrapper = element('label', label);
    const input = element('input');
    Object.assign(input, { type: 'number', name: key, min: '0', max: { dose_g: 1000, yield_g: 10000 }[key] || 100, step: 'any' });
    wrapper.append(input);
    $('#measurements').append(wrapper);
  }
}

function allowSave(enabled) {
  $('#save').disabled = $('#advance').disabled = !enabled;
  $('#pick').hidden = enabled;
}

function drawReview(review = view.review || {}) {
  allowSave(review.state === 'accepted' || review.state === 'excluded');
  $('#status').replaceChildren(status(view));
  const changes = [view.telemetry_changed && '遥测或配方', view.context_changed && '豆子或研磨信息'].filter(Boolean);
  let warning = '';
  if (changes.length) warning = changes.join('、') + '已变化，请核对本杯后重新保存。';
  else if (view.review && view.base_revision_id !== view.current_revision_id) warning = '原记录已更新，标注基于源版本 ' + view.base_revision_id + '。';
  if (view.soft_deleted_at) warning = '源端已删除，仅供查阅。';
  $('#warning').hidden = !warning;
  $('#warning').textContent = warning;
  $('#fields').disabled = !!view.soft_deleted_at;
  $('.actions').hidden = !!view.soft_deleted_at;
  const { previous } = view.session;
  clearOldPreference();
  $('#previousLabel').textContent = previousLabel(previous);
  $('#preference').hidden = !previous;
  oldPreference = stalePreference(review, previous);
  if (oldPreference) {
    $('#previousChoice').hidden = $('#oldPreference').hidden = false;
    $('#oldPreference span').textContent = staleLabel(oldPreference);
  }
  for (const button of form.querySelectorAll('[data-key]')) {
    const { key, value } = button.dataset;
    const selected = Array.isArray(review[key]) ? review[key].includes(value) : String(review[key]) === value;
    button.setAttribute('aria-pressed', selected && !(key === 'preference' && oldPreference));
  }
  for (const input of form.querySelectorAll('input:not([type=checkbox]),textarea')) input.value = review[input.name] ?? '';
  form.elements.golden.checked = !!review.golden;
  copiedSetup = undefined;
  setupGrinder(form, view.bean);
  setupButton($('#useSetup'), form, view, copy => {
    copiedSetup = copy;
    $('#setupFields').open = true;
    if ('dose_g' in copy.values) $('#measuredFields').open = true;
    markDirty();
  });
  $('#taste').hidden = !view.bean.eligible || !!tastingLabel(view.review);
  $('#markGolden').textContent = view.review?.golden ? '取消收藏' : view.state === 'pending' ? '纳入分析并收藏' : '收藏本杯';
  const context = view.shot.workflow?.context || {};
  form.elements.coffee_batch.placeholder = view.bean.batch || context.coffeeName || '同一批次请用相同名称';
  form.elements.grinder.placeholder = view.bean.grinder || '型号或编号';
  form.elements.grind_setting.placeholder = view.bean.grind_setting || '刻度';
  const origins = { manual: '本地标注', automatic: '新杯自动关联', source: 'Decaid 批次' };
  $('#beanOrigin span').textContent = view.bean.batch ? origins[view.bean.origin] + ' · ' + view.bean.batch : '选择豆档案中的批次或输入新批次。';
  updateEnjoyment();
  $('#clear').disabled = !view.review;
  $('#versions').hidden = !view.history.length;
  $('#versions small').textContent = view.history.length + ' 版';
  $('#versions div').replaceChildren();
  for (const event of view.history) {
    const row = element('details');
    const label = event.review ? statuses[event.review.state] : '已清除';
    row.append(element('summary', 'v' + event.version + ' · ' + stamp(event.created_at) + ' · ' + label));
    if (event.review) {
      row.append(element('pre', JSON.stringify(event.review, null, 2)));
      const canRestore = event.version !== view.version && !view.soft_deleted_at;
      if (canRestore && event.review.state === 'pending') {
        const copy = element('button', '将参数填入草稿');
        copy.type = 'button';
        copy.onclick = () => {
          const { state, ...setup } = event.review;
          applySetup(form, setup);
          markDirty();
          $('#editSetup').click();
        };
        row.append(copy);
      } else if (canRestore) {
        const restore = element('button', '恢复此版');
        restore.type = 'button';
        restore.onclick = () => {
          if (confirm('恢复为新版本并替换当前草稿？')) save(event.review, false);
        };
        row.append(restore);
      }
    }
    $('#versions div').append(row);
  }
  dirty = false;
  updateTools();
  $('#failure').hidden = true;
  $('#changes').textContent = view.version ? '已保存 · v' + view.version : '';
}

function readReview() {
  const review = { ...oldPreference };
  for (const button of form.querySelectorAll('[data-key][aria-pressed=true]')) {
    const { key, value } = button.dataset;
    if (key in tags) (review[key] ??= []).push(value);
    else if (key === 'repeat') review[key] = value === 'true';
    else if (key === 'preference') Object.assign(review, preferenceFields(value, view.session.previous));
    else if (key !== 'rating') review[key] = key in sensory ? Number(value) : value;
  }
  if (form.elements.golden.checked) review.golden = true;
  for (const input of form.querySelectorAll('input:not([type=checkbox]),textarea')) {
    const value = input.type === 'text' ? input.value.trim() : input.value;
    if (value !== '') review[input.name] = input.type === 'number' ? input.valueAsNumber : value;
  }
  omitGrinderDefaults(form, view.bean, review);
  return review;
}

function updateTools() {
  for (const button of document.querySelectorAll('.labTools button, #taste')) button.disabled = dirty;
  $('#markGolden').disabled = dirty || !view.bean.eligible;
  $('#startTrial').disabled = dirty || !view.bean.eligible || !view.shot_timestamp_utc;
  $('#reportTrial').disabled = $('#startTrial').disabled;
  $('#reportTaste').disabled = $('#taste').disabled;
  $('#reportTaste').hidden = $('#taste').hidden;
  const excluded = $('#decision [data-value=excluded][aria-pressed=true]') || $('#qa [aria-pressed=true]');
  form.elements.golden.disabled = !!excluded || (!view.bean.eligible && !view.review);
  if (excluded) form.elements.golden.checked = false;
}

function markDirty() {
  dirty = true;
  updateTools();
  $('#draftNote').hidden = false;
  $('#chatDraft').hidden = false;
  updateEnjoyment();
  $('#changes').textContent = '未保存';
}

function updateEnjoyment() {
  const value = view.features.outcome.enjoyment;
  const button = $('#useEnjoyment');
  button.hidden = !(value > 0 && value <= 10) || !!view.soft_deleted_at || $('#rating').value !== '' || $('#rating').validity.badInput;
  button.textContent = '将 Decaid 喜好分 ' + value + ' 填入草稿';
}

$('#useEnjoyment').onclick = () => {
  $('#rating').value = view.features.outcome.enjoyment;
  $('#rating').dispatchEvent(new Event('input', { bubbles: true }));
  $('#rating').focus();
};

function lock(value) {
  busy = value;
  $('#editor').inert = value;
  $('#sidebar').inert = value;
  $('#detail').inert = value;
  if (!value && filtersPending) {
    filtersPending = false;
    if (filterParams() !== query) queueMicrotask(applyFilters);
  }
  if (!value && pendingLink) queueMicrotask(openLink);
}

function resetFilters(values = query) {
  const params = new URLSearchParams(values);
  for (const el of filters.elements) {
    if (!el.name) continue;
    if (el.type === 'checkbox') el.checked = params.has(el.name);
    else el.value = params.get(el.name) || (el.name === 'sort' ? 'newest' : '');
  }
}

async function load(position, params, preferId, expectedSource) {
  let offset = Math.max(0, Math.floor(position / limit) * limit);
  const focus = preferId ? '&focus=' + encodeURIComponent(preferId) : '';
  const getPage = () => request('/api/v1/history?' + params + '&local_dates=true&limit=' + limit + '&offset=' + offset + focus);
  let result = await getPage();
  if (!result.items.length && result.total && offset) {
    offset = Math.floor((result.total - 1) / limit) * limit;
    result = await getPage();
  }
  const match = result.items.find(row => row.source_shot_id === preferId);
  if (expectedSource && result.source_instance !== expectedSource) throw new Error('来源已变更，请刷新。');
  if (expectedSource && !match) throw new Error('该杯已更新，请刷新。');
  const selected = match || result.items[Math.max(0, Math.min(position - result.offset, result.items.length - 1))];
  const detail = selected ? await request(detailUrl(selected.source_shot_id)) : null;
  if (detail && detail.source_instance !== result.source_instance) throw new Error('来源已变更，请刷新。');
  if (expectedSource && (detail.source_shot_id !== preferId || detail.soft_deleted_at)) throw new Error('该杯已更新，请刷新。');
  const sourceChanged = result.source_instance !== page?.source_instance;
  if (sourceChanged || pinnedId === detail?.source_shot_id) pinnedId = null;
  clearChat();
  view = detail;
  page = result;
  if (sourceChanged) await coach.settings();
  if (!view) coach.draw(null, mode);
  query = params;
  dirty = false;
  for (const button of document.querySelectorAll('.labTools button')) button.disabled = false;
  drawList();
  if (view) {
    drawDetail();
  } else if (params) {
    empty('没有符合条件的萃取', '调整筛选条件或清除筛选，查看其他记录。', '清除筛选', () => filters.reset());
  } else {
    const offline = $('#sync').disabled && !syncing;
    empty('暂无萃取记录', offline ? '设置 DECAID_BASE_URL 并重启服务，即可同步 Decaid 历史。' : '同步 Decaid 历史后，在这里查看曲线并标注每一杯。',
          offline ? '' : '同步历史', sync);
  }
  $('#more').classList.toggle('filtered', [...$('#advanced').querySelectorAll('input,select')].some(el => el.type === 'checkbox' ? el.checked : el.value));
}

async function navigate(position = 0, params = query, preferId, expectedSource) {
  if (busy) return;
  if (dirty && !confirm('本杯还有未保存的标注。放弃草稿并继续？')) {
    clearTimeout(searchTimer);
    resetFilters();
    return;
  }
  const focused = document.activeElement;
  lock(true);
  try {
    await load(position, params, preferId, expectedSource);
    return true;
  } catch (error) {
    if (params === filterParams()) resetFilters();
    if (!page) empty('历史读取失败', error.message, '重新加载', () => location.reload());
    else notify(error.message);
  } finally {
    lock(false);
    if (filters.contains(focused)) focused.focus({ preventScroll: true });
  }
}

function writeReview(old, review, setupToken) {
  return request(reviewUrl(old.source_shot_id), {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source_instance: old.source_instance, base_revision_id: old.current_revision_id,
                           expected_version: old.version, review, setup_token: setupToken }),
  });
}

async function save(review, advance, setupToken) {
  if (busy) return;
  clearTimeout(searchTimer);
  const pendingQuery = filters.checkValidity() ? filterParams() : query;
  lock(true);
  $('#failure').hidden = true;
  const position = page.offset + idx();
  const old = view;
  const nextId = page.items[idx() + 1]?.source_shot_id ?? page.next_id;
  try {
    const saved = await writeReview(old, review, setupToken);
    Object.assign(old, saved);
    old.history.unshift(saved);
    drawReview();
    updateInbox();
    notify(review ? '已保存 · v' + saved.version : '已清除，可从历史恢复');
    try {
      const target = advance && nextId ? nextId : old.source_shot_id;
      await load(pendingQuery === query ? position : 0, pendingQuery, target);
      if (view && view.source_shot_id !== old.source_shot_id) {
        $('#editor').scrollTop = 0;
        $('#detail').scrollTop = 0;
        if (matchMedia('(max-width: 1060px)').matches) $('#detail').scrollIntoView();
      }
    } catch (error) {
      old.prediction = { status: 'refresh', neighbors: [] };
      old.advice = { status: 'refresh' };
      old.report = { status: 'refresh' };
      clearChat();
      if (['predict', 'adjust', 'assistant', 'report'].includes(mode)) drawWorkspace();
      notify('标注已保存，列表刷新失败。' + error.message);
    }
  } catch (error) {
    const failure = $('#failure');
    failure.hidden = false;
    failure.replaceChildren(element('span', error.message));
    if (error.code === 'review_conflict') {
      const reload = element('button', '加载最新版');
      reload.type = 'button';
      reload.onclick = () => navigate(position, query, old.source_shot_id);
      failure.append(reload);
      if (review && dirty) {
        const reapply = element('button', '将草稿应用到最新版');
        reapply.type = 'button';
        reapply.onclick = reapplyDraft;
        failure.append(reapply);
      }
    }
  } finally {
    lock(false);
  }
}

async function reapplyDraft() {
  const draft = readReview();
  const base = view.review || {};
  lock(true);
  try {
    const latest = await request(detailUrl(view.source_shot_id));
    if (latest.source_instance !== view.source_instance) throw new Error('来源已变更，请刷新。');
    const stale = discardStaleSetup(copiedSetup, draft, latest);
    const copy = stale ? undefined : copiedSetup;
    const merged = mergeFeedback(base, draft, latest);
    const changed = Object.keys({ ...base, ...draft }).filter(key => !comparisonKeys.includes(key)
      && JSON.stringify(base[key]) !== JSON.stringify(draft[key])
      && JSON.stringify(base[key]) !== JSON.stringify(latest.review?.[key]));
    const compareAgain = draft.preference && !matchesPrevious(draft, latest.session.previous);
    view = latest;
    clearChat();
    drawDetail();
    drawReview(merged);
    copiedSetup = copy;
    markDirty();
    const names = { ...sensory, ...measures, coffee_batch: '豆名或批次', grinder: '磨豆机', grind_setting: '研磨刻度',
                    state: '样本状态', rating: '评分', note: '备注', repeat: '复刻意愿', satisfaction: '满意度', next_action: '下一杯',
                    flavors: '风味', observations: '萃取观察', issues: '数据问题', palate: '口感', golden: '黄金萃取' };
    const conflicts = changed.length ? '双方都改过' + changed.map(key => names[key]).join('、') + '，已保留你的输入。' : '';
    $('#failure').replaceChildren(element('span', conflicts + (compareAgain ? '上一杯已变化，请核对偏好。' : '')
      + (stale ? '已移除过期的会话建议。' : '') + '已加载最新版，请核对草稿后保存。'));
    $('#failure').hidden = false;
    $('#versions').open = true;
  } catch (error) {
    notify(error.message);
  } finally {
    lock(false);
  }
}

async function sync(token) {
  if (syncing) return;
  syncing = true;
  $('#sync').disabled = true;
  $('#lastSync').textContent = '同步中…';
  try {
    const suffix = typeof token === 'string' ? '?confirm_deletions=' + encodeURIComponent(token) : '';
    const result = await request('/api/v1/sync' + suffix, { method: 'POST' });
    if (result.held_deletions) notify(result.held_deletions + ' 杯从源端消失，已保留并等待核对。');
    else notify('已同步 ' + result.processed + ' 杯' + (result.error_count ? '，失败 ' + result.error_count + ' 杯' : ''));
    if (!dirty && !busy && !$('dialog[open]') && await refreshHistory()) await Promise.all([updateInbox(true), hub.refresh()]);
  } catch (error) {
    notify(error.message);
  } finally {
    syncing = false;
    $('#sync').disabled = false;
    await health().catch(error => notify(error.message));
  }
}

function filterParams() {
  const params = new URLSearchParams(new FormData(filters));
  for (const [key, value] of [...params]) if (!value || (key === 'sort' && value === 'newest')) params.delete(key);
  return params.toString();
}

function applyFilters() {
  clearTimeout(searchTimer);
  if (busy) filtersPending = true;
  else if (filters.reportValidity()) navigate(0, filterParams());
}
filters.oninput = event => {
  clearTimeout(searchTimer);
  if (event.target.type === 'search') searchTimer = setTimeout(applyFilters, 350);
};
filters.onchange = event => { if (event.target.type !== 'search') applyFilters(); };
filters.onsubmit = event => { event.preventDefault(); applyFilters(); };
filters.onreset = () => setTimeout(applyFilters, 0);
$('#more').onclick = () => {
  $('#advanced').hidden = !$('#advanced').hidden;
  $('#more').setAttribute('aria-expanded', !$('#advanced').hidden);
};
$('#refresh').onclick = () => { health().catch(error => notify(error.message)); refreshLab(); };
$('#back').onclick = () => navigate(page.offset - limit);
$('#forward').onclick = () => navigate(page.offset + limit);
$('#prev').onclick = () => navigate(page.offset + idx() - 1);
$('#next').onclick = () => navigate(page.offset + idx() + 1);
$('#sync').onclick = sync;
$('#clear').onclick = () => { if (confirm('清除这杯标注？可从标注历史恢复。')) save(null, false); };
form.onsubmit = event => {
  event.preventDefault();
  if (form.elements.golden.checked && !form.elements.coffee_batch.value.trim() && (!view.bean.batch || view.bean.origin === 'manual')) {
    $('#editSetup').click();
    notify('请填写本杯豆批次后再收藏。');
    return;
  }
  const review = readReview();
  if (review.preference && (review.state === 'excluded' || review.issues?.length)
      && comparisonKeys.some(key => review[key] !== view.review?.[key])) {
    notify('本杯已排除或存在数据问题，请取消新选的上一杯偏好。');
    return;
  }
  if (!$('#save').disabled) save(review, event.submitter === $('#advance'), copiedSetup?.token);
};
form.oninput = markDirty;
$('#rating').oninput = () => {
  for (const button of $('#scores').children) {
    button.setAttribute('aria-pressed', button.dataset.value === $('#rating').value);
  }
};
function queueLink() {
  pendingLink = parseDeepLink(location.hash);
  return openLink();
}

async function openLink() {
  if (!pendingLink || openingLink || busy || $('dialog[open]')) return;
  const hash = location.hash;
  const link = pendingLink;
  pendingLink = null;
  openingLink = true;
  try {
    if (!page || link.source !== page.source_instance) return notify('通知链接来自其他 Decaid 来源，未打开。');
    if (!ready()) return notify('请先保存当前标注，再打开通知链接。');
    const linked = await request(reviewUrl(link.shot));
    if (hash !== location.hash) return;
    if (linked.source_instance !== link.source) return notify('通知链接来自其他 Decaid 来源，未打开。');
    if (busy || $('dialog[open]')) {
      pendingLink = link;
      return;
    }
    if (!ready()) return notify('请先保存当前标注，再打开通知链接。');
    const rated = !!tastingLabel(linked.review);
    const opened = rated || link.view === 'report' || !linked.bean.eligible
      ? await selectShot(link.shot, link.source, 'report')
      : await lab.openQuick(link.shot, link.source, linked);
    if (opened && hash === location.hash) {
      if (rated) notify('这杯已品饮，已打开萃取报告。');
      history.replaceState(null, '', location.pathname + location.search);
    }
  } catch (error) {
    notify(error.message);
  } finally {
    openingLink = false;
    if (pendingLink) queueMicrotask(openLink);
  }
}

function refreshHistory(id = view?.source_shot_id) {
  return navigate(page?.offset || 0, query, id);
}

function updateInbox(prompt = false) {
  return lab.refreshTools(prompt && !pendingLink && !openingLink).catch(error => notify(error.message));
}

async function refreshLab(id) {
  if (await refreshHistory(id)) await Promise.all([updateInbox(), hub.refresh()]);
}

async function selectShot(id, source, nextMode = 'detail', section) {
  if (busy || dirty) return;
  if (page?.source_instance !== source) return notify('来源已变更，请刷新。');
  clearTimeout(searchTimer);
  const previous = mode;
  mode = nextMode;
  if (section) report.select(section);
  resetFilters('');
  if (!await navigate(0, '', id, source)) {
    mode = previous;
    resetFilters();
    return;
  }
  hub.showHistory();
  $('#detail').scrollTop = 0;
  if (matchMedia('(max-width: 1060px)').matches) $('#detail').scrollIntoView();
  return true;
}

const ready = () => !busy && !dirty && filterParams() === query;
function refreshAfterLink() {
  const dialog = $('dialog[open]');
  if (dialog) dialog.addEventListener('close', refreshAfterLink, { once: true });
  else if (ready()) refreshLab();
  else historyVersion = undefined;
}
const openGrinders = createGrinderPicker({ $, element, request, source: () => page?.source_instance,
  onLinked: refreshAfterLink });
for (const button of document.querySelectorAll('[aria-controls="grinderPicker"]')) {
  button.onclick = () => openGrinders(button.form.elements.grinder);
}
const lab = createLab({ request, reviewUrl, writeReview, selectShot, refresh: refreshLab, ready, notify, palate: tags.palate });
const hub = createWorkspace({ request, reviewUrl, element, notify, ready, source: () => page?.source_instance,
  selectShot, openQuick: lab.openQuick, refreshLab });
const report = createReport({ $, element, request, openComparison, reviewUrl, describe, statuses: diagnosticStatuses, evidence(event, channels) {
  $('[data-mode=detail]').click();
  focusInterval(event, channels);
} });
const coach = createCoach({ $, request, element, showEvidence, onChange() {
  clearChat();
  if (view && !busy && ['report', 'assistant'].includes(mode)) drawWorkspace();
} });
$('#reportTrial').onclick = () => $('#startTrial').click();
$('#reportTaste').onclick = () => $('#taste').click();
for (const button of document.querySelectorAll('#reportActions [data-open]')) {
  button.onclick = () => $('[data-mode=' + button.dataset.open + ']').click();
}
$('#startTrial').onclick = () => hub.start(view);
$('#taste').onclick = () => lab.openQuick(view.source_shot_id, view.source_instance);
$('#openGolden').onclick = () => $('[data-mode=golden]').click();
$('#markGolden').onclick = () => {
  const review = { ...view.review, state: 'accepted' };
  if (review.golden) delete review.golden;
  else if (!view.bean.batch) {
    $('#editSetup').click();
    notify('请填写豆批次，勾选收藏并保存。');
    return;
  } else review.golden = true;
  save(review, false);
};
window.onbeforeunload = event => {
  if (dirty || ($('#quick').open && !$('#saveQuick').disabled)) { event.preventDefault(); event.returnValue = true; }
};
buildEditor();
historyVersion = await health().catch(error => notify(error.message));
await navigate();
window.addEventListener('hashchange', queueLink);
document.addEventListener('close', openLink, true);
pendingLink = parseDeepLink(location.hash);
await Promise.all([updateInbox(true), openLink(), hub.refresh()]);
if (autoSync) {
  const poll = async () => {
    try {
      await watchHistory();
    } catch {
      $('#lastSync').textContent = '等待工作台恢复连接…';
    }
    setTimeout(poll, 5000);
  };
  setTimeout(poll, 5000);
}
