export function shotRequest(view, aiVersion) {
  return {
    source_instance: view.source_instance,
    source_shot_id: view.source_shot_id,
    current_revision_id: view.current_revision_id,
    version: view.version,
    window: view.baseline.window,
    accepted_only: view.baseline.accepted_only,
    ai_version: aiVersion,
  };
}

export function filterModels(models, query) {
  const term = query.trim().toLowerCase();
  return models.filter(model => model.id.toLowerCase().includes(term) || model.name?.toLowerCase().includes(term));
}

function createModelPicker({ $, element, fetchModels, confirmEndpoint }) {
  const model = $('#aiModel');
  const toggle = $('#pickModel');
  const panel = $('#modelPicker');
  const search = $('#modelSearch');
  const options = $('#modelOptions');
  const info = $('#modelInfo');
  const refresh = $('#refreshModels');
  let generation = 0;
  let models = [];
  let active = -1;
  let searchTimer;

  function render() {
    clearTimeout(searchTimer);
    searchTimer = null;
    const matches = filterModels(models, search.value);
    active = -1;
    search.removeAttribute('aria-activedescendant');
    options.replaceChildren(...matches.map(({ id, name }, index) => {
      const option = element('div', name || id);
      option.id = 'modelOption' + index;
      option.setAttribute('role', 'option');
      if (name && name !== id) option.append(element('small', id));
      option.onclick = () => {
        model.value = id;
        model.dispatchEvent(new Event('input', { bubbles: true }));
        expand(false);
        model.focus();
      };
      return option;
    }));
    options.scrollTop = 0;
    $('#noModels').hidden = !!matches.length;
  }

  function expand(open) {
    clearTimeout(searchTimer);
    searchTimer = null;
    panel.hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
    search.setAttribute('aria-expanded', String(open));
    search.removeAttribute('aria-activedescendant');
    toggle.textContent = open ? '收起列表' : models.length ? '选择模型' : '获取模型列表';
    search.value = '';
    if (open) {
      render();
      search.focus();
    } else options.replaceChildren();
  }

  function clear() {
    generation++;
    models = [];
    info.className = '';
    info.textContent = '';
    toggle.disabled = refresh.disabled = false;
    expand(false);
  }

  async function load(action) {
    const current = ++generation;
    toggle.disabled = refresh.disabled = true;
    info.className = '';
    info.textContent = action === 'cache' ? '' : '正在获取模型列表…';
    try {
      let result = await fetchModels(action === 'refresh');
      if (current !== generation) return;
      if (action === 'open' && !result.models.length) result = await fetchModels(true);
      if (current !== generation) return;
      models = result.models;
      if (!models.length) return;
      const date = new Date(result.fetched_at).toLocaleString('zh-CN', { dateStyle: 'short', timeStyle: 'short' });
      info.textContent = '已缓存 ' + models.length + ' 个模型 · ' + date;
      if (action === 'open') expand(true);
      else if (!panel.hidden) render();
      else toggle.textContent = '选择模型';
    } catch (error) {
      if (current !== generation) return;
      info.className = 'caution';
      info.textContent = error.message + (models.length ? ' 仍可使用已缓存的 ' + models.length + ' 个模型。' : ' 可手动填写模型 ID。');
    } finally {
      if (current === generation) toggle.disabled = refresh.disabled = false;
    }
  }

  toggle.onclick = () => {
    if (models.length) expand(panel.hidden);
    else if ($('#aiBaseUrl').reportValidity() && confirmEndpoint()) load('open');
  };
  refresh.onclick = () => load('refresh');
  search.oninput = () => {
    if (models.length <= 500) return render();
    clearTimeout(searchTimer);
    options.replaceChildren();
    search.removeAttribute('aria-activedescendant');
    searchTimer = setTimeout(render, 100);
  };
  search.onkeydown = event => {
    if (event.isComposing || !['ArrowDown', 'ArrowUp', 'Enter', 'Escape'].includes(event.key)) return;
    event.preventDefault();
    if (event.key === 'Escape') {
      expand(false);
      toggle.focus();
      return;
    }
    if (searchTimer) render();
    const rows = options.children;
    if (!rows.length) return;
    if (event.key === 'Enter') return rows[Math.max(0, active)].click();
    rows[active]?.removeAttribute('aria-selected');
    if (event.key === 'ArrowDown') active = (active + 1) % rows.length;
    else active = active <= 0 ? rows.length - 1 : active - 1;
    rows[active].setAttribute('aria-selected', 'true');
    search.setAttribute('aria-activedescendant', rows[active].id);
    rows[active].scrollIntoView({ block: 'nearest' });
  };
  return { clear, readCache: () => load('cache') };
}

export function createCoach({ $, request, element, showEvidence, onChange }) {
  let state;
  let settingsGeneration = 0;
  let reportGeneration = 0;
  let reportTimer;
  const generate = $('#generateReport');
  const status = $('#aiReportStatus');
  const fields = $('#aiForm fieldset');
  const feedback = $('#aiFeedback');
  const dialog = $('#aiDialog');
  const baseUrl = $('#aiBaseUrl');
  const key = $('#aiKey');
  let keyEndpoint;
  const picker = createModelPicker({
    $, element, confirmEndpoint,
    fetchModels: refresh => post('models', { ...versionFields(), ...providerFields(), refresh }),
  });
  const cloud = $('#cloudChat');
  const chat = createConversation(body => post('chat', body));

  function post(action, body) {
    return request('/api/v1/ai/' + action, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body) });
  }

  function versionFields() {
    return { source_instance: state.source_instance, version: state.version, provider_hash: state.provider_hash };
  }

  function normalizeEndpoint(address) {
    return address.trim().replace(/\/+$/, '').replace(/^https?:/i, scheme => scheme.toLowerCase());
  }

  function providerFields() {
    return { base_url: normalizeEndpoint(baseUrl.value), api_key: key.value.trim() };
  }

  function confirmEndpoint() {
    const { base_url: address, api_key: draft } = providerFields();
    if (!draft || keyEndpoint === address) return true;
    if (!confirm('接口地址已更改，确认将刚填写的 API Key 用于 ' + address + '？')) return false;
    keyEndpoint = address;
    return true;
  }

  function hideKey() {
    key.type = 'password';
    $('#showKey').textContent = '显示';
  }

  function clearCredentials() {
    key.value = '';
    keyEndpoint = null;
    hideKey();
    picker.clear();
  }

  function updateForm() {
    const enabled = $('#aiEnabled').checked;
    const address = providerFields().base_url;
    const sameEndpoint = state?.base_url === address;
    const reuse = state?.configured && sameEndpoint;
    key.required = !reuse && (enabled || !!state?.configured);
    key.placeholder = reuse ? '已配置，留空沿用当前密钥' : '填写服务商的 API Key';
    const keyHint = !sameEndpoint && state?.configured && !key.value ? '接口地址已更改，请重新填写密钥并确认是否启用。'
      : '密钥保存在 Quality Lab 服务器，保存后页面只显示配置状态。';
    $('#aiKeyHint').textContent = address.startsWith('http:') ? keyHint + 'HTTP 会明文传输密钥和请求内容。' : keyHint;
    $('#aiAuto').disabled = !enabled;
    if (!enabled) $('#aiAuto').checked = false;
    $('#aiModel').required = enabled;
    $('#testAI').disabled = !enabled || !state?.enabled || !sameEndpoint || !!key.value || state.model !== $('#aiModel').value.trim()
      || state.automatic !== $('#aiAuto').checked || state.daily_limit !== Number($('#aiLimit').value);
  }

  function setState(next) {
    const changed = state?.source_instance !== next?.source_instance || state?.version !== next?.version
      || state?.enabled !== next?.enabled || state?.provider_hash !== next?.provider_hash;
    state = next && { ...next, base_url: normalizeEndpoint(next.base_url) };
    clearCredentials();
    baseUrl.value = state?.base_url || '';
    $('#resetProvider').hidden = !state?.custom_provider;
    $('#aiProvider').textContent = state ? '当前来源 · ' + state.source_instance : '';
    $('#aiUsage').textContent = state ? '今日调用 ' + state.calls + ' / ' + (state.daily_limit ? state.daily_limit : '不限')
      + '，已记录令牌 ' + state.tokens : '';
    $('#aiEnabled').checked = !!state?.enabled;
    $('#aiAuto').checked = !!state?.automatic;
    $('#aiModel').value = state?.model || '';
    $('#aiLimit').value = state?.daily_limit ?? 0;
    updateForm();
    if (state && dialog.open) picker.readCache();
    if (changed) onChange();
  }

  async function settings(action = 'load') {
    const generation = ++settingsGeneration;
    fields.disabled = true;
    $('#retryAI').hidden = true;
    feedback.className = '';
    feedback.textContent = { load: '正在读取设置…', test: '正在测试连接…', save: '正在保存…', reset: '正在恢复默认接口…' }[action];
    try {
      let next;
      if (action === 'load') next = await request('/api/v1/ai/settings');
      else if (action === 'test') next = await post('test', { source_instance: state.source_instance, ai_version: state.version });
      else if (action === 'reset') next = await post('settings', {
        ...versionFields(), reset_provider: true, enabled: false, automatic: false, model: '', daily_limit: state.daily_limit,
      });
      else next = await post('settings', {
        ...versionFields(), ...providerFields(),
        enabled: $('#aiEnabled').checked,
        automatic: $('#aiAuto').checked, model: $('#aiModel').value.trim(), daily_limit: Number($('#aiLimit').value),
      });
      if (generation !== settingsGeneration) return;
      setState(next);
      feedback.textContent = { load: '', test: '连接成功。测试只发送了模拟问题。',
        reset: '已恢复默认接口，云端 AI 已关闭。',
        save: state.enabled ? '设置已保存，可点击「测试连接」。' : '设置已保存，云端 AI 已关闭。' }[action];
    } catch (error) {
      if (generation !== settingsGeneration) return;
      if (action === 'load') {
        setState(null);
        $('#aiProvider').textContent = '无法读取 AI 设置。';
        $('#retryAI').hidden = false;
      }
      feedback.className = 'caution';
      feedback.textContent = error.message;
    } finally {
      if (generation === settingsGeneration) fields.disabled = !state;
    }
  }

  $('#retryAI').onclick = () => settings();
  $('#aiSettings').onclick = () => {
    dialog.showModal();
    settings();
  };
  dialog.addEventListener('close', clearCredentials);
  $('#showKey').onclick = () => {
    if (key.type === 'text') return hideKey();
    key.type = 'text';
    $('#showKey').textContent = '隐藏';
  };
  $('#resetProvider').onclick = () => {
    if (confirm('清除当前来源的自定义密钥、模型和列表缓存，恢复服务器默认接口并关闭云端 AI？')) settings('reset');
  };
  $('#aiForm').oninput = event => {
    if (event.target.id === 'modelSearch') return;
    if (event.target === baseUrl && state?.enabled && providerFields().base_url !== state.base_url) {
      $('#aiEnabled').checked = false;
    }
    if (event.target === key) keyEndpoint = providerFields().base_url;
    if (event.target === key || event.target === baseUrl) picker.clear();
    updateForm();
    feedback.className = '';
    feedback.textContent = $('#testAI').disabled && $('#aiEnabled').checked ? '保存设置后可测试连接。' : '';
  };
  $('#aiForm').onsubmit = event => {
    event.preventDefault();
    if (!fields.disabled && confirmEndpoint()) settings('save');
  };
  $('#testAI').onclick = () => settings('test');

  function evidence(reply) {
    const box = element('div', null, 'aiEvidence');
    for (const item of reply.evidence) {
      const button = element('button', item.label + ' · ' + item.value);
      button.type = 'button';
      button.onclick = () => showEvidence(item);
      box.append(button);
    }
    return box;
  }

  function showReport(result) {
    generate.hidden = true;
    status.textContent = (result.cached ? '已读取本地缓存' : '刚刚生成') + ' · ' + result.model;
    const labels = { observation: '观察', hypothesis: '可能原因', suggestion: '下一杯建议', tasting: '品饮时留意' };
    for (const [key, label] of Object.entries(labels)) {
      const part = result.report[key];
      const section = element('section');
      section.append(element('strong', label), element('p', part.text), evidence(part));
      $('#aiSections').append(section);
    }
  }

  async function loadReport(body, generation, action = 'cached', attempts = 20) {
    generate.disabled = true;
    if (action === 'report') status.textContent = '正在请求云端 AI…';
    try {
      const result = await post(action, body);
      if (generation !== reportGeneration) return;
      if (result.report) return showReport(result);
      if (!result.pending) {
        status.textContent = '生成时将本杯、会话上一杯的指标和统计摘要发送给 ' + state.provider + ' · ' + state.model;
        generate.disabled = false;
        return;
      }
    } catch (error) {
      if (generation !== reportGeneration) return;
      if (error.code !== 'ai_pending') {
        status.textContent = error.message + ' 下方可查看本地分析。';
        generate.disabled = false;
        return;
      }
    }
    status.textContent = '正在生成解读…';
    if (attempts > 0) reportTimer = setTimeout(() => loadReport(body, generation, 'cached', attempts - 1), 2000);
    else {
      status.textContent = '解读仍在处理中，请稍后重新打开报告。';
      generate.disabled = false;
    }
  }

  function available(view) {
    return state?.enabled && state.source_instance === view?.source_instance && view?.bean?.eligible
      && !view.soft_deleted_at && !['ineligible', 'refresh'].includes(view.report.status);
  }

  function privacy(view) {
    $('#cloudOption').hidden = !available(view);
    if (!available(view)) cloud.checked = false;
    $('#chatPrivacy').textContent = cloud.checked
      ? '将发送本杯指标、所需历史和品饮反馈摘要、问题及最近 4 轮云端对话至 ' + state.provider + ' · ' + state.model
      : '问题只在当前浏览器处理。换杯或刷新后清空对话。';
  }

  function draw(view, mode) {
    privacy(view);
    clearTimeout(reportTimer);
    const generation = ++reportGeneration;
    $('#aiSections').replaceChildren();
    $('#aiReport').hidden = mode !== 'report' || !available(view);
    if ($('#aiReport').hidden) return;
    const body = shotRequest(view, state.version);
    generate.hidden = false;
    generate.onclick = () => loadReport(body, generation, 'report');
    status.textContent = '正在读取本地缓存…';
    loadReport(body, generation);
  }

  return {
    settings, draw, privacy, evidence, chat,
    ask: (view, question) => chat.ask(view, state.version, question),
  };
}

export function createConversation(request) {
  let turns = [];
  let generation = 0;
  let pending = false;

  async function ask(view, aiVersion, question) {
    if (pending) return null;
    const current = generation;
    pending = true;
    try {
      const response = await request({ ...shotRequest(view, aiVersion), question, history: turns });
      if (current !== generation) return null;
      const text = response?.answer?.text;
      if (typeof text === 'string' && text) turns = [...turns.slice(-3), { question, answer: text }];
      return response;
    } catch (error) {
      if (current !== generation) return null;
      throw error;
    } finally {
      if (current === generation) pending = false;
    }
  }

  return {
    ask,
    clear() {
      generation += 1;
      turns = [];
      pending = false;
    },
    busy: () => pending,
  };
}
