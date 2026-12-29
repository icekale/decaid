import { fmt } from './findings.js';

const reasons = { filled: '已有参数', stale: '待复核', excluded: '已排除', reviewed: '已标注' };
const labels = { coffee_batch: '豆批次', grinder: '磨豆机', grind_setting: '刻度' };
const size = 20;

function changeText(changes) {
  if (changes.state) return '排除未标注样本';
  return Object.entries(changes).map(([key, value]) => labels[key] + ' ' + value).join(' · ');
}

function range(rows, field, unit) {
  const values = rows.map(row => row[field]).filter(Number.isFinite);
  if (!values.length) return null;
  const min = Math.min(...values);
  const max = Math.max(...values);
  return (min === max ? fmt(min) : fmt(min) + '–' + fmt(max)) + unit;
}

export function organizer({ $, element, entry, button, title, details, show, records, matches, identity,
  submit, post, refreshLab, notify }) {
  const picked = new Map();
  const ignored = new Set();
  const form = $('#batchForm');
  const check = $('#selectPage');
  const dialog = $('#confirmBatch');
  let page = 0;
  let data;
  let byId;
  let visible = [];
  let filtered = [];

  function update() {
    const count = visible.filter(row => picked.has(row.source_shot_id)).length;
    check.checked = count > 0 && count === visible.length;
    check.disabled = !visible.length;
    check.indeterminate = count > 0 && count < visible.length;
    $('#selectedCount').textContent = '已选 ' + picked.size + ' / 200 杯 · 筛选 ' + filtered.length + ' 杯';
    $('#previewBatch').disabled = !picked.size || picked.size > 200;
    $('#resetPick').disabled = !picked.size;
    const exclude = $('#batchKind').value === 'exclude';
    $('#fillFields').hidden = exclude;
    $('#batchHelp').textContent = exclude ? '仅排除未标注记录，保留原始数据和历史。'
      : '只补空白。所填字段中有任一项已有值时，跳过整杯。评分和标注状态保留。';
  }

  function choose(row, selected) {
    if (selected) picked.set(row.source_shot_id, row);
    else picked.delete(row.source_shot_id);
  }

  function list() {
    const pages = Math.max(1, Math.ceil(filtered.length / size));
    page = Math.min(page, pages - 1);
    visible = filtered.slice(page * size, (page + 1) * size);
    const target = $('#pickList');
    target.replaceChildren();
    for (const row of visible) {
      const line = element('div', null, 'bar');
      const label = element('label');
      const input = element('input');
      input.type = 'checkbox';
      input.checked = picked.has(row.source_shot_id);
      input.onchange = () => { choose(row, input.checked); update(); };
      const info = element('span', title(row));
      info.append(element('small', details(row)));
      label.append(input, info);
      line.append(label, button('详情', () => show(row), 'link'));
      target.append(line);
    }
    if (!visible.length) target.textContent = '没有符合条件的记录';
    $('#prevPick').disabled = !page;
    $('#nextPick').disabled = page >= pages - 1;
    $('#pickPage').textContent = (page + 1) + ' / ' + pages;
    update();
  }

  function suggestions() {
    const panel = $('#suggestions');
    const target = $('#suggestions .labList');
    const allowed = new Set(filtered);
    target.replaceChildren();
    for (const group of data.groups) {
      const rows = group.ids.map(id => byId.get(id)).filter(row => allowed.has(row));
      if (rows.length < 2) continue;
      const first = rows[0];
      const key = JSON.stringify(group.ids);
      if (ignored.has(key)) continue;
      const label = rows.at(-1).day + ' 至 ' + first.day + ' · ' + rows.length + ' 杯';
      const info = [first.profile, first.coffee, first.grinder, first.setting,
        '目标 ' + fmt(first.target_dose, ' g') + ' → ' + fmt(first.target_yield, ' g'),
        range(rows, 'pressure', ' bar'), range(rows, 'flow', ' mL/s'), range(rows, 'resistance', ' bar·s/mL'),
        group.uncertain && '豆或研磨信息不完整'].filter(Boolean).join(' · ');
      const card = element('div');
      card.append(entry(label, info, () => records('候选分组', rows)));
      const controls = element('div', null, 'pair');
      controls.append(button('选择此组', () => {
        picked.clear();
        for (const row of rows.slice(0, 200)) choose(row, true);
        page = Math.floor(filtered.indexOf(first) / size);
        list();
        if (rows.length > 200) notify('已选择前 200 杯。');
        form.elements.coffee_batch.focus();
      }), button('豆档案', () => $('#goBeans').click()), button('忽略', () => {
        ignored.add(key);
        suggestions();
      }));
      card.append(controls);
      target.append(card);
    }
    panel.hidden = !target.childElementCount;
    $('#suggestions summary').textContent = '可能属于同一批的萃取 · ' + target.childElementCount + ' 组';
  }

  function filter() {
    const start = $('#fromDay').value;
    const end = $('#toDay').value;
    const scope = $('#scopePick').value;
    filtered = data.items.filter(row => {
      if ((start || end) && (!row.day || row.day < start || (end && row.day > end))) return false;
      if (scope === 'unknown' && (!row.eligible || row.batch)) return false;
      if (scope === 'skipped' && row.eligible) return false;
      if (scope === 'pending' && row.state !== 'pending') return false;
      return matches(row, $('#searchPick').value);
    });
    list();
    suggestions();
  }

  for (const input of document.querySelectorAll('#organize .formGrid input, #scopePick')) {
    input.oninput = () => { page = 0; filter(); };
  }
  $('#resetPick').onclick = () => { picked.clear(); list(); };
  $('#prevPick').onclick = () => { page--; list(); };
  $('#nextPick').onclick = () => { page++; list(); };
  check.onchange = () => { for (const row of visible) choose(row, check.checked); list(); };
  $('#batchKind').onchange = update;

  function confirm(summary, rows, action, label, skipped = []) {
    $('#previewSummary').textContent = summary;
    const items = $('#previewItems');
    items.replaceChildren();
    for (const id of rows) items.append(element('p', byId.has(id) ? title(byId.get(id)) + ' · ' + id : id));
    for (const item of skipped) {
      const row = byId.get(item.source_shot_id);
      items.append(element('p', '跳过 · ' + reasons[item.reason] + ' · ' + (row ? title(row) : item.source_shot_id), 'caution'));
    }
    const alert = $('#confirmBatch [role=alert]');
    alert.hidden = true;
    const apply = $('#applyBatch');
    apply.textContent = label;
    apply.disabled = !rows.length;
    apply.onclick = () => submit(apply, async () => {
      const result = await action();
      dialog.close();
      picked.clear();
      notify((result.undone ? '已撤销 ' : '已更新 ') + result.count + ' 杯');
      await refreshLab();
    }, alert);
    dialog.showModal();
  }

  form.onsubmit = event => {
    event.preventDefault();
    const changes = {};
    if ($('#batchKind').value === 'exclude') changes.state = 'excluded';
    else for (const key of Object.keys(labels)) {
      const value = form.elements[key].value.trim();
      if (value) changes[key] = value;
    }
    if (!Object.keys(changes).length) return notify('请至少填写一个参数。');
    const payload = { source_instance: data.source_instance, shots: [...picked.values()].map(identity), changes };
    submit($('#previewBatch'), async () => {
      const preview = await post('batches/preview', payload);
      const summary = changeText(changes) + ' · 将更新 ' + preview.count + ' 杯，跳过 ' + preview.skipped.length + ' 杯';
      confirm(summary, preview.ids, () => post('batches', { ...payload, token: preview.token }), '确认应用', preview.skipped);
    }).finally(update);
  };

  function draw(report, batches) {
    data = report;
    byId = new Map(data.items.map(row => [row.source_shot_id, row]));
    for (const [id, row] of picked) {
      const current = byId.get(id);
      if (!current || current.version !== row.version || current.current_revision_id !== row.current_revision_id) {
        picked.clear();
        notify('选择中有记录已变化，请重新选择。');
        break;
      }
    }
    filter();
    const history = $('#batchHistory');
    history.replaceChildren();
    if (!batches.length) history.append(element('p', '暂无批量操作', 'small'));
    for (const batch of batches) {
      const row = element('div', null, 'bar');
      const label = changeText(batch.changes) + ' · ' + batch.count + ' 杯';
      const info = element('span', label);
      info.append(element('small', new Date(batch.created_at).toLocaleString('zh-CN', { timeZone: data.timezone })));
      const undo = button('撤销', () => confirm('撤销 ' + label + '。其中任一杯被修改或删除后，整批无法撤销。', batch.ids,
        () => post('batches/undo', { source_instance: data.source_instance, token: batch.token }), '确认撤销'));
      row.append(info, batch.undone ? element('small', '已撤销') : undo);
      history.append(row);
    }
  }
  return { draw };
}
