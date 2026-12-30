const endpoint = '/api/v1/grinder-profiles';

export function createGrinderPicker({ $, element, request, source }) {
  const dialog = $('#grinderPicker');
  const cancel = $('#grinderPicker [data-close]');
  const form = $('#grinderForm');
  const search = $('#grinderName');
  const submit = $('#addGrinder');
  const list = $('#grinderList');
  const status = $('#grinderStatus');
  let target, origin, items;
  let generation = 0;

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
    submit.disabled = !name;
    submit.textContent = matches.some(item => item.name === name && item.favorite) ? '选用' : '保存并选用';
    status.textContent = matches.length ? '点击机型选用 · 常用置顶'
      : name ? '未找到匹配机型，可保存为常用。' : '输入机型，保存你的第一台磨豆机。';
    list.replaceChildren();
    for (const item of matches) {
      const row = element('div', null, 'bar');
      const pick = element('button', item.name, 'chooseGrinder');
      const details = [];
      if (item.favorite) details.push('常用');
      if (item.count) details.push('萃取 ' + item.count + ' 杯');
      if (!details.length) details.push(item.draft ? '当前填写' : '豆档案');
      pick.append(element('small', details.join(' · ')));
      if (item.name === target.value.trim()) pick.setAttribute('aria-current', 'true');
      pick.onclick = () => choose(item.name);
      const favorite = element('button', item.favorite ? '移出常用' : '设为常用', 'link');
      favorite.setAttribute('aria-label', favorite.textContent + ' ' + item.name);
      favorite.onclick = () => update({ name: item.name, favorite: !item.favorite });
      row.append(pick, favorite);
      list.append(row);
    }
  }

  async function update(change, select = false) {
    const token = ++generation;
    form.inert = list.inert = true;
    cancel.disabled = !!change;
    status.textContent = change ? '正在保存…' : '正在读取档案…';
    try {
      const data = await request(endpoint, change && { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source_instance: origin, ...change }) });
      if (!dialog.open || token !== generation) return;
      if (data.source_instance !== origin || source() !== origin) {
        items = null;
        list.replaceChildren();
        throw new Error('来源已变更，请重新加载页面。');
      }
      if (select) return choose(change.name);
      items = data.items;
      const current = target.value.trim();
      if (current && !items.some(item => item.name === current)) {
        items = [{ name: current, draft: true }, ...items];
      }
      draw();
    } catch (error) {
      if (token !== generation) return;
      status.textContent = error.code === 'invalid_review' ? '请检查磨豆机名称和当前来源。'
        : error instanceof TypeError ? '连接中断，请重试。' : error.message;
    } finally {
      if (token === generation) {
        form.inert = list.inert = !items;
        cancel.disabled = false;
      }
    }
  }

  dialog.oncancel = event => { if (cancel.disabled) event.preventDefault(); };
  search.oninput = draw;
  form.onsubmit = event => {
    event.preventDefault();
    const name = search.value.trim();
    if (!name || form.inert) return;
    if (items.some(item => item.name === name && item.favorite)) return choose(name);
    return update({ name, favorite: true }, true);
  };

  return input => {
    target = input;
    origin = source();
    items = null;
    search.value = '';
    submit.disabled = true;
    submit.textContent = '保存并选用';
    list.replaceChildren();
    dialog.showModal();
    return update();
  };
}
