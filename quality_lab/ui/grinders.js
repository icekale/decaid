import { setupDialImport } from './catalog.js';

const endpoint = '/api/v1/grinder-profiles';

export function setupGrinder(form, bean) {
  const { grinder, grind_setting: dial } = form.elements;
  const defaultLabel = form.querySelector('.grinderDefault');
  const hint = form.querySelector('.previousDial');
  const confirm = hint.querySelector('button');
  const settings = bean.previous_grind_settings || {};
  if (bean.grinder_default) {
    if (!grinder.value) grinder.value = bean.grinder;
    defaultLabel.textContent = ' · 默认磨豆机 ' + bean.grinder;
  }
  const implicitGrinder = grinder.value ? '' : bean.grinder;
  let edited = !!dial.value;

  function suggest() {
    const name = grinder.value.trim() || implicitGrinder;
    defaultLabel.hidden = !bean.grinder_default || name !== bean.grinder;
    const previous = name && Object.hasOwn(settings, name) ? settings[name] : '';
    hint.hidden = edited || !previous;
    delete dial.dataset.previous;
    if (edited) return;
    dial.value = previous || '';
    if (previous) {
      dial.dataset.previous = previous;
      hint.querySelector('small').textContent = name + ' 上次刻度 · ' + previous;
      confirm.textContent = '确认本杯刻度';
    }
  }

  grinder.oninput = suggest;
  dial.oninput = () => {
    edited = !!dial.value.trim();
    delete dial.dataset.previous;
    hint.hidden = true;
  };
  confirm.onclick = () => {
    if (dial.dataset.previous) {
      delete dial.dataset.previous;
      confirm.textContent = '已确认 · 撤销';
    } else {
      suggest();
    }
    form.dispatchEvent(new Event('input', { bubbles: true }));
  };
  suggest();
}

export function omitGrinderDefaults(form, bean, draft) {
  if (bean.grinder_default && draft.grinder === bean.grinder) delete draft.grinder;
  if (draft.grind_setting === form.elements.grind_setting.dataset.previous) delete draft.grind_setting;
}

export function applySetup(form, values) {
  for (const [key, value] of Object.entries(values)) {
    const input = form.elements[key];
    input.value = value;
    if (key === 'grinder' || key === 'grind_setting') input.dispatchEvent(new Event('input', { bubbles: true }));
  }
}

export function createGrinderPicker({ $, element, request, source, onLinked }) {
  const dialog = $('#grinderPicker');
  const cancel = $('#grinderPicker [data-close]');
  const form = $('#grinderForm');
  const search = $('#grinderName');
  const submit = $('#addGrinder');
  const newDefault = $('#newDefaultGrinder');
  const list = $('#grinderList');
  const status = $('#grinderStatus');
  const history = $('#grinderHistory');
  let target, origin, items, defaultName;
  let generation = 0;
  const resetImport = setupDialImport($, dialog, 'grinder', name => {
    search.value = name;
    draw();
  });

  function choose(name) {
    if (target.value !== name) {
      target.value = name;
      target.dispatchEvent(new Event('input', { bubbles: true }));
    }
    dialog.close();
  }

  function draw() {
    const name = search.value.trim();
    const query = name.toLowerCase();
    const matches = items.filter(item => item.name.toLowerCase().includes(query));
    const exact = matches.find(item => item.name === name);
    submit.disabled = !name;
    submit.textContent = exact?.favorite ? '选用' : '保存并选用';
    newDefault.hidden = !name || !!exact;
    status.textContent = defaultName ? '当前默认 · ' + defaultName : '尚未设置默认磨豆机';
    if (!matches.length) status.textContent += name ? ' · 未找到匹配机型' : ' · 可输入新机型';
    list.replaceChildren();
    for (const item of matches) {
      const active = item.name === defaultName;
      const row = element('div', null, 'bar');
      const pick = element('button', item.name, 'chooseGrinder');
      const details = [];
      if (active) details.push('默认');
      else if (item.favorite) details.push('常用');
      if (item.decaid) details.push('Decaid');
      if (item.dial) details.push('AI 调豆助手');
      if (item.count) details.push('萃取 ' + item.count + ' 杯');
      if (!details.length) details.push(item.draft ? '当前填写' : '豆档案');
      pick.append(element('small', details.join(' · ')));
      if (item.name === target.value.trim()) pick.setAttribute('aria-current', 'true');
      pick.onclick = () => choose(item.name);
      const favorite = element('button', item.favorite ? '移出常用' : '设为常用', 'link');
      favorite.hidden = active;
      favorite.setAttribute('aria-label', favorite.textContent + ' ' + item.name);
      favorite.onclick = () => update({ name: item.name, favorite: !item.favorite });
      const toggle = element('button', active ? '取消默认' : '设为默认', 'defaultGrinder');
      toggle.setAttribute('aria-label', toggle.textContent + ' ' + item.name);
      toggle.onclick = () => update({ name: item.name, default: !active });
      row.append(pick, favorite, toggle);
      list.append(row);
    }
  }

  async function update(change, select = false, message = '') {
    const token = ++generation;
    form.inert = list.inert = history.inert = $('#grinderImport').inert = true;
    cancel.disabled = !!change;
    status.textContent = change ? '正在保存…' : '正在读取档案…';
    try {
      const data = await request(endpoint, change && { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source_instance: origin, ...change }) });
      if (!dialog.open || token !== generation) return;
      if (data.source_instance !== origin || source() !== origin) {
        items = null;
        history.hidden = true;
        list.replaceChildren();
        throw new Error('来源已变更，请重新加载页面。');
      }
      if (select) return choose(change.name);
      items = data.items;
      defaultName = data.default;
      history.open = false;
      history.hidden = !data.history;
      if (data.history) {
        $('#grinderHistoryCount').textContent = '批量关联历史萃取 · ' + data.history.count + ' 杯';
        $('#grinderHistoryTarget').textContent = '将 ' + data.history.count + ' 杯有刻度、缺少磨豆机的萃取关联到「'
          + defaultName + '」。仅在 Quality Lab 中生效，保留原刻度和标注。';
        $('#linkGrinderHistory').onclick = () => update({ name: data.default, link_history: data.history.token });
      }
      const current = target.value.trim();
      if (current && !items.some(item => item.name === current)) {
        items = [{ name: current, draft: true }, ...items];
      }
      draw();
      if (message) status.textContent = message;
      if (data.linked_count) {
        status.textContent = '已将 ' + data.linked_count + ' 杯萃取关联到「' + defaultName + '」。';
        onLinked();
      }
    } catch (error) {
      if (token !== generation) return;
      if (change?.link_history && error.code === 'review_conflict') {
        history.hidden = true;
        return update(null, false, '默认磨豆机或历史记录已变化，请重新确认。');
      }
      status.textContent = error.code === 'invalid_review' ? '请检查磨豆机名称和当前来源。'
        : error instanceof TypeError ? '连接中断，请重试。' : error.message;
    } finally {
      if (token === generation) {
        form.inert = list.inert = history.inert = $('#grinderImport').inert = !items;
        cancel.disabled = false;
      }
    }
  }

  dialog.oncancel = event => { if (cancel.disabled) event.preventDefault(); };
  search.oninput = draw;
  newDefault.onclick = () => update({ name: search.value.trim(), default: true });
  form.onsubmit = event => {
    event.preventDefault();
    const name = search.value.trim();
    if (!name || form.inert) return;
    if (items.some(item => item.name === name && item.favorite)) return choose(name);
    return update({ name, favorite: true }, true);
  };

  return input => {
    resetImport();
    target = input;
    origin = source();
    items = null;
    search.value = '';
    history.hidden = true;
    newDefault.hidden = true;
    submit.disabled = true;
    submit.textContent = '保存并选用';
    list.replaceChildren();
    dialog.showModal();
    return update();
  };
}
