import { date, fmt } from './findings.js';
import { matchesPrevious, nextActions, palate, preferences, tastingLabel } from './feedback.js';
import { dialValue } from './trials.js';

function dialChanged(before, after) {
  return before.grinder && before.grinder === after.grinder && !before.inferred_grind && !after.inferred_grind
    && before.setting && after.setting && dialValue(before.setting) !== dialValue(after.setting);
}

export function sessionSummary(rows) {
  if (rows.length < 2) return '';
  const lines = [];
  const changes = rows.filter((row, i) => i && dialChanged(rows[i - 1], row)).length;
  if (changes) lines.push('刻度调整 ' + changes + ' 次');
  const first = rows[0].duration_seconds;
  const last = rows.at(-1).duration_seconds;
  if (first != null && last != null) lines.push('首末时长 ' + fmt(first) + ' → ' + fmt(last, ' s'));
  const rated = rows.filter(row => row.satisfaction);
  const happy = rated.filter(row => ['happy', 'excellent'].includes(row.satisfaction));
  if (rated.length) lines.push('满意及以上 ' + happy.length + '/' + rated.length + ' 杯');
  return lines.join(' · ');
}

export function changeSummary(before, after) {
  const changes = [];
  if (dialChanged(before, after)) {
    changes.push('刻度 ' + before.setting + ' → ' + after.setting);
  }
  function delta(key, name, unit) {
    if (before[key] == null || after[key] == null) return;
    const diff = +(after[key] - before[key]).toFixed(2);
    if (diff) changes.push(name + (diff > 0 ? ' +' : ' ') + fmt(diff, unit, 2));
  }
  if (before.dose_source !== 'target' && after.dose_source !== 'target') delta('dose_g', '粉量', ' g');
  delta('yield_g', '液重', ' g');
  delta('duration_seconds', '时长', ' s');
  return changes.join(' · ');
}

export function sessions({ $, element, entry, button, title, details, show, taste, report, go, submit, post, refresh }, choose) {
  let limit = 20;
  $('#sessionBeans').onclick = () => $('#beans').click();

  function draw(data, trials) {
    const { groups, edges, gap_minutes, ambiguous, token, beans } = data.sessions;
    const rows = new Map(data.items.map(item => [item.source_shot_id, item]));
    const boundaries = new Map(edges.map(edge => [edge.after, edge]));
    const active = trials.some(trial => ['waiting', 'paired'].includes(trial.status));
    const linked = new Map();
    for (const trial of trials) {
      for (const [role, label] of [['before', '基准杯'], ['after', '调整后']]) {
        const id = trial[role]?.source_shot_id;
        if (!id) continue;
        if (!linked.has(id)) linked.set(id, []);
        linked.get(id).push({ trial, label });
      }
    }
    async function openTrial(trial) {
      await go('trials');
      const cards = Array.from($('#trialList').children);
      cards.find(card => card.dataset.trial === trial.id)?.scrollIntoView({ block: 'center' });
    }
    const save = (control, payload) => submit(control, async () => {
      await post('sessions', { source_instance: data.source_instance, token, ...payload });
      await refresh();
    });
    $('#sessionGap').value = gap_minutes;
    $('#sessionSettings').onsubmit = event => {
      event.preventDefault();
      save(event.submitter, { action: 'gap', minutes: $('#sessionGap').valueAsNumber });
    };
    $('#sessionCount').textContent = groups.length + ' 个会话 · 按萃取时间排列'
      + (ambiguous ? ' · ' + ambiguous + ' 杯时间重复或缺少时区，仅在历史中显示' : '');

    function boundary(edge, first, batch) {
      const controls = element('div', null, 'pair');
      const { before, after, override, same_recipe } = edge;
      const label = first ? '与前一组并入同一会话' : '从这杯拆分';
      const prior = rows.get(before);
      if (first) controls.append(element('small', '前一组末杯 · ' + date(prior.shot_timestamp) + ' · ' + prior.profile));
      const change = button(label, () => {
        if (first && (!same_recipe || batch)
          && !confirm('合并将沿用前一组的会话设置。' + (same_recipe ? '' : '两杯配方不同。') + '确认合并？')) return;
        save(change, { action: first ? 'merge' : 'split', before, after });
      }, 'link');
      controls.append(change);
      if (override) {
        const reset = button('恢复自动分组', () => save(reset, { action: 'auto', before, after }));
        controls.append(reset);
      }
      return controls;
    }

    function setup(group) {
      const wrap = element('div', null, 'pair sessionSetup');
      const select = element('select');
      select.setAttribute('aria-label', '会话豆批次');
      select.add(new Option('选择会话豆批次', ''));
      for (const bean of beans) select.add(new Option([bean.batch, bean.name].filter(Boolean).join(' · '), bean.batch));
      select.value = group.batch || '';
      const apply = button('应用', () => save(apply, { action: 'setup', first: group.ids[0], batch: select.value || null }));
      const info = element('small');
      select.onchange = () => {
        apply.disabled = (select.value || null) === group.batch;
        const bean = beans.find(entry => entry.batch === select.value);
        info.textContent = bean ? [bean.roast_date && '烘焙 ' + bean.roast_date, bean.grinder,
          bean.grind_setting && '刻度 ' + bean.grind_setting, bean.dose && fmt(bean.dose, ' g', 2), '品饮时可选填入'].filter(Boolean).join(' · ') : '';
      };
      select.onchange();
      wrap.append(select, apply, info);
      return wrap;
    }

    function card(group) {
      const items = group.ids.map(id => rows.get(id));
      const start = date(items[0].shot_timestamp);
      const last = items.at(-1);
      const panel = element('section', null, 'card');
      const heading = element('div', null, 'bar');
      heading.append(element('h2', start + ' · ' + items.length + ' 杯'));
      if (!active) heading.append(button('以末杯开始实验', () => choose(last), 'link'));
      panel.append(heading);
      const summary = sessionSummary(items);
      if (summary) panel.append(element('small', summary));
      if (beans.length) panel.append(setup(group));
      items.forEach((row, index) => {
        const line = element('div', null, 'sessionRow');
        const info = element('div', null, 'sessionInfo');
        const previous = items[index - 1];
        info.append(entry(title(row), details(row), () => show(row)));
        if (previous) {
          const diff = changeSummary(previous, row);
          if (diff) info.append(element('small', '较上一杯 · ' + diff));
        }
        const preference = row.preference && (matchesPrevious(row, previous) ? preferences[row.preference] : '上一杯已变，请复核偏好');
        const feedback = [...row.palate.map(tag => palate[tag]), preference, nextActions[row.next_action]].filter(Boolean).join(' · ');
        if (feedback) info.append(element('b', feedback));
        const actions = element('div', null, 'pair');
        actions.append(button('体检', () => report(row, 'summary')));
        if (!tastingLabel(row)) actions.append(button('品饮', () => taste(row), 'primary'));
        for (const { trial, label } of linked.get(row.source_shot_id) || []) {
          actions.append(button('调参实验 · ' + label, () => openTrial(trial), 'link'));
        }
        const edge = boundaries.get(row.source_shot_id);
        if (previous) actions.append(boundary(edge, false));
        line.append(info, actions);
        panel.append(line);
      });
      const priorEdge = boundaries.get(group.ids[0]);
      if (priorEdge) panel.append(boundary(priorEdge, true, group.batch));
      return panel;
    }

    function render() {
      $('#sessionList').replaceChildren(...groups.slice(0, limit).map(card));
      $('#moreSessions').hidden = groups.length <= limit;
    }
    $('#moreSessions').onclick = () => { limit += 20; render(); };
    render();
  }
  return { draw };
}
