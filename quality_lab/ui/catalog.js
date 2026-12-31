export function dialNames(data, kind) {
  if (data?.format !== 'trace-pro-dial' || data.version !== 1 || !['trace-pro', 'trace-pro-ai'].includes(data.source)) {
    throw new Error('Invalid Trace Pro export');
  }
  const records = kind === 'bean' ? data.memory?.people : data.memory?.mills;
  const names = new Set();
  for (const record of records ?? []) {
    const value = kind === 'bean' ? record?.bag : record?.name;
    if (typeof value !== 'string') continue;
    const name = value.trim();
    if (name && name.length <= 120 && !/[\p{C}\p{Z}]/u.test(name.replaceAll(' ', ''))) names.add(name);
  }
  return [...names];
}

export function setupDialImport($, dialog, kind, apply) {
  const id = '#' + kind + 'Import';
  const input = $(id + ' input');
  const select = $(id + ' select');
  const status = $(id + ' small');
  const label = kind === 'bean' ? '豆袋名' : '磨豆机';
  let generation = 0;

  function clear() {
    generation++;
    status.textContent = '';
    select.replaceChildren();
    select.hidden = true;
  }
  function reset() {
    clear();
    input.value = '';
    $(id).open = false;
  }
  input.onchange = async () => {
    clear();
    const file = input.files[0];
    if (!file) return;
    if (file.size > 16 * 1024 * 1024) {
      status.textContent = '请选择不超过 16 MB 的调豆备份。';
      return;
    }
    const token = generation;
    try {
      const text = await file.text();
      if (generation !== token || !dialog.open) return;
      const names = dialNames(JSON.parse(text), kind);
      if (!names.length) {
        status.textContent = '备份中没有可用的' + label + '。';
        return;
      }
      select.replaceChildren(new Option('选择' + label + '填入草稿', ''), ...names.map(name => new Option(name, name)));
      select.hidden = false;
    } catch {
      if (generation === token) status.textContent = '请使用 Trace Pro 导出的调豆数据 JSON 文件。';
    }
  };
  select.onchange = () => {
    if (select.value) apply(select.value);
    select.value = '';
  };
  dialog.onclose = reset;
  return reset;
}
