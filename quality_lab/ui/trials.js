import { date as stamp, fmt } from './findings.js';

const changes = { grind: '研磨刻度', dose: '粉量', temperature: '配方起始温度', batch: '豆批次',
  grinder: '磨豆机', target_yield: '目标液重' };
const results = { better: '明显改善', slightly: '略有改善', same: '没有变化', worse: '更差了' };
const statuses = { waiting: '等待配对', paired: '待品饮反馈', complete: '已完成', cancelled: '已取消' };
const roles = { before: '基准杯', after: '调整后' };
const doseOrigins = { manual: '手填', annotation: '源注释', target: '目标值' };
const fields = [
  ['batch', '豆批次'], ['grinder', '磨豆机'], ['grind', '刻度'], ['dose', '粉量 g'],
  ['target_yield', '目标液重 g'], ['yield_g', '液重 g'], ['error', '液重偏差 g'], ['duration_seconds', '时长 s'],
  ['pressure', '压力 bar'], ['flow', '流量 mL/s'], ['temperature', '配方 °C'], ['group_temperature', '冲煮头 °C'],
  ['rating', '评分'],
];

function warning(key) {
  if (key === 'intervening') return '请先处理更早的候选杯';
  if (key === 'inferred_grind') return '刻度来自豆档案默认值';
  if (key === 'controls') return '配方、设备、来源或用豆条件有变化';
  if (key.startsWith('missing_')) return '缺少' + changes[key.slice(8)];
  return changes[key] + '与预期不同';
}

export function dialValue(setting) {
  return /^[0-9]+([.,，][0-9]+)?$/.test(setting) ? Number(setting.replace(/[,，]/, '.')) : setting;
}

function value(row, key) {
  if (key === 'error') return row.target_yield && row.yield_g ? row.yield_g - row.target_yield : null;
  if (key === 'grind') return dialValue(row.grind);
  return row[key];
}

function display(row, key) {
  const v = value(row, key);
  if (v == null) return '—';
  if (key === 'dose') return fmt(v, ' ' + doseOrigins[row.dose_basis], 2);
  if (key === 'grind') return row.grind + (row.inferred_grind ? ' 默认' : '');
  return typeof v === 'number' ? fmt(v, '', 2) : v;
}

export function experiments({ $, element, button, notify, show, records, identity, submit, post, refresh,
  source, reviewUrl, request, ready, openTrials }) {
  const dialog = $('#newTrial');
  const parameter = $('#parameter');
  const input = $('#targetParam');
  const alert = $('#newTrial [role=alert]');
  const draft = new Map();

  async function choose(row) {
    try {
      const view = await request(reviewUrl(row.source_shot_id));
      if (!ready() || $('dialog[open]')) return;
      if (view.source_instance !== source() || row.version !== view.version || row.current_revision_id !== view.current_revision_id) {
        return notify('基准杯已变更，请刷新后重新选择。');
      }
      start(view);
    } catch (error) { notify(error.message); }
  }

  function start(view) {
    if (!ready()) return;
    const { current, parameter: suggestedKey, suggested } = view.advice;
    if (!view.shot_timestamp_utc || !view.bean.eligible || !current) return notify('请选用带时区且参数完整的有效样本。');
    const available = Array.from(parameter.options).filter(option => {
      option.disabled = !current[option.value];
      return !option.disabled;
    });
    if (!available.length) return notify('请先补录研磨刻度或粉量。');
    parameter.value = suggestedKey || available[0].value;
    alert.hidden = true;
    $('#baseInfo').textContent = stamp(view.shot_timestamp) + ' · ' + view.profile_display + ' · ' + (view.bean.batch || '未知批次');
    parameter.onchange = () => {
      const key = parameter.value;
      const basis = key === 'dose' ? '（' + doseOrigins[current.dose_source] + '）' : '';
      $('#currentParam').textContent = '当前' + changes[key] + ' ' + current[key] + basis
        + (key === suggestedKey ? ' · 历史建议 ' + suggested : '');
      input.type = key === 'grind' ? 'text' : 'number';
      input.step = 'any';
      input.min = '0.01';
      input.max = key === 'dose' ? '100' : '110';
      input.value = key === suggestedKey ? suggested : '';
    };
    parameter.onchange();
    const id = Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16)).join('-');
    $('#trialForm').onsubmit = event => {
      event.preventDefault();
      const key = parameter.value;
      const target = key === 'grind' ? input.value.trim() : input.valueAsNumber;
      const payload = { action: 'start', source_instance: view.source_instance, id, before: identity(view), parameter: key, target };
      if (suggestedKey) payload.suggestion = { parameter: suggestedKey, target: suggested };
      submit($('#createTrial'), async () => {
        try {
          await post('experiments', payload);
        } catch (error) {
          if (error.code === 'invalid_review') throw new Error('请输入与当前设置不同的有效目标。');
          if (error.code === 'review_conflict') throw new Error('已有进行中的实验，或基准杯已更新。请在调参实验中核对。');
          throw error;
        }
        dialog.close();
        await openTrials();
      }, alert);
    };
    dialog.showModal();
    input.focus();
  }

  function action(trial, label, name, payload, className) {
    const control = button(label, () => {
      if (name === 'cancel' && !confirm('结束本次实验？已记录的对照数据会保留。')) return;
      if (name === 'skip' && !confirm('从本次实验跳过这杯？')) return;
      const args = payload();
      if (name === 'pair' && args.acknowledge && !confirm('有干扰或缺失参数。确认记录这组对照并保留警告？')) return;
      submit(control, async () => {
        await post('experiments', { action: name, id: trial.id, version: trial.version, source_instance: source(), ...args });
        draft.delete(trial.id);
        await refresh();
      });
    }, className);
    return control;
  }

  function comparison(trial, row) {
    const table = element('table', null, 'compareTrial');
    const header = table.createTHead().insertRow();
    for (const label of ['指标', '基准杯', trial.after ? '调整后' : '候选杯', '变化']) header.append(element('th', label));
    const body = table.createTBody();
    for (const [key, label] of fields) {
      const a = value(trial.before, key);
      const b = value(row, key);
      const line = body.insertRow();
      if (key === trial.parameter) line.className = 'adjusted';
      const diff = Number.isFinite(a) && Number.isFinite(b) ? (b > a ? '+' : '') + fmt(b - a, '', 2) : '—';
      for (const text of [label, display(trial.before, key), display(row, key), diff]) line.insertCell().textContent = text;
    }
    return table;
  }

  function pair(card, trial, row) {
    const open = button(stamp(row.shot_timestamp) + ' · ' + row.profile, () => show(row), 'link');
    open.disabled = trial.deleted.includes('after');
    card.append(open, comparison(trial, row));
    if (row.warnings.length) card.append(element('p', '干扰因素 · ' + row.warnings.map(warning).join('，'), 'caution'));
    else card.append(element('p', '已记录的参数符合预期 · 1 组对照', 'small'));
    if (row.rating == null || trial.before.rating == null) card.append(element('p', '两杯评分不全，无法从评分判断口感改善。', 'small'));
    if (trial.status === 'waiting') {
      const controls = element('div', null, 'pair');
      controls.append(action(trial, row.matched ? '确认配对' : '确认带干扰的对照', 'pair',
        () => ({ token: row.token, acknowledge: !row.matched }), 'primary'),
        action(trial, '跳过这杯', 'skip', () => ({ token: row.token })));
      card.append(controls);
    }
  }

  function feedback(card, trial) {
    const note = element('textarea');
    note.maxLength = 1000;
    note.placeholder = '记录风味变化或操作细节（可选）';
    note.value = draft.get(trial.id) || '';
    note.oninput = () => draft.set(trial.id, note.value);
    const controls = element('div', null, 'pair');
    for (const [key, label] of Object.entries(results)) {
      controls.append(action(trial, label, 'feedback', () => ({ result: key, note: note.value.trim() })));
    }
    card.append(element('h2', '这次调整后的口感怎么样？'), note, controls);
  }

  function trialCard(trial) {
    const card = element('section', null, 'card');
    card.dataset.trial = trial.id;
    const heading = element('div', null, 'bar');
    heading.append(element('h2', changes[trial.parameter] + ' · ' + display(trial.before, trial.parameter) + ' → ' + trial.target),
      element('b', statuses[trial.status]));
    const baseline = button('基准杯 · ' + stamp(trial.before.shot_timestamp) + ' · ' + trial.before.profile
      + ' · ' + (trial.before.batch || '未知批次'), () => show(trial.before), 'link');
    baseline.disabled = trial.deleted.includes('before');
    card.append(heading, element('small', '开始于 ' + stamp(trial.started_at) + ' · 已跳过 ' + trial.skipped.length + ' 杯'), baseline);
    if (trial.suggestion) card.append(element('small', (trial.followed_suggestion ? '采纳建议' : '自定目标')
      + ' · 当时建议' + changes[trial.suggestion.parameter] + ' ' + trial.suggestion.target));
    for (const role of trial.changed) card.append(element('p', roles[role] + '已修改，显示实验快照。', 'caution'));
    for (const role of trial.deleted) card.append(element('p', roles[role] + '源记录已删除，显示实验快照。', 'caution'));
    if (trial.after) pair(card, trial, trial.after);
    if (trial.status === 'waiting') {
      if (trial.before_start_count) card.append(element('p', '新同步的 ' + trial.before_start_count
        + ' 杯萃取时间早于实验开始，已跳过。若是刚萃取的，请核对设备和服务器时间。', 'caution'));
      if (trial.baseline_blocked) card.append(element('p', '基准杯参数或有效性已变更，请取消实验并重新选择。'));
      else if (!trial.candidates.length) card.append(element('p', '等待同步实验开始后萃取的新杯。请保持其他参数一致。'));
      else {
        pair(card, trial, trial.candidates[0]);
        for (const other of trial.candidates.slice(1)) {
          card.append(element('p', stamp(other.shot_timestamp) + ' · ' + other.warnings.map(warning).join('，'), 'small'));
        }
      }
    }
    if (trial.status === 'paired') feedback(card, trial);
    if (trial.result) card.append(element('b', '个人反馈 · ' + results[trial.result]), element('p', trial.note));
    if (['waiting', 'paired'].includes(trial.status)) card.append(action(trial, '取消实验', 'cancel', () => ({}), 'link'));
    return card;
  }

  function draw(data, items) {
    const rows = data.items.filter(row => row.eligible && row.day);
    $('#chooseBase').disabled = !rows.length;
    $('#chooseBase').onclick = () => records('选择基准杯', rows, choose);
    $('#startHere').hidden = items.some(trial => ['waiting', 'paired'].includes(trial.status));
    $('#trialList').replaceChildren(...items.map(trialCard));
  }
  return { draw, start, choose };
}
