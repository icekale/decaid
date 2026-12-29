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

export function createCoach({ $, request, element, showEvidence, onChange }) {
  let state;
  let settingsGeneration = 0;
  let reportGeneration = 0;
  let reportTimer;
  const generate = $('#generateReport');
  const status = $('#aiReportStatus');
  const fields = $('#aiForm fieldset');
  const feedback = $('#aiFeedback');
  const cloud = $('#cloudChat');
  const chat = createConversation(body => post('chat', body));

  function post(action, body) {
    return request('/api/v1/ai/' + action, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body) });
  }

  function updateForm() {
    const enabled = $('#aiEnabled').checked;
    $('#aiAuto').disabled = !enabled;
    if (!enabled) $('#aiAuto').checked = false;
    $('#aiModel').required = enabled;
    $('#testAI').disabled = !enabled || !state?.enabled || state.model !== $('#aiModel').value.trim()
      || state.automatic !== $('#aiAuto').checked || state.daily_limit !== Number($('#aiLimit').value);
  }

  function setState(next) {
    const changed = state?.source_instance !== next?.source_instance || state?.version !== next?.version
      || state?.enabled !== next?.enabled || state?.provider_hash !== next?.provider_hash;
    state = next;
    fields.disabled = !state?.configured;
    $('#aiProvider').textContent = state?.configured ? state.provider + ' · ' + state.source_instance
      : '请先在服务端配置 QUALITY_LAB_AI_API_KEY 并重启服务。';
    $('#aiUsage').textContent = state ? '今日调用 ' + state.calls + ' / ' + state.daily_limit + '，已记录令牌 ' + state.tokens : '';
    $('#aiEnabled').checked = !!state?.enabled;
    $('#aiAuto').checked = !!state?.automatic;
    $('#aiModel').value = state?.model || '';
    $('#aiLimit').value = state?.daily_limit ?? 30;
    updateForm();
    if (changed) onChange();
  }

  async function settings(action = 'load') {
    const generation = ++settingsGeneration;
    fields.disabled = true;
    feedback.className = '';
    feedback.textContent = { load: '正在读取设置…', test: '正在测试连接…', save: '正在保存…' }[action];
    try {
      let next;
      if (action === 'load') next = await request('/api/v1/ai/settings');
      else if (action === 'test') next = await post('test', { source_instance: state.source_instance, ai_version: state.version });
      else next = await post('settings', {
        source_instance: state.source_instance, version: state.version, provider_hash: state.provider_hash,
        enabled: $('#aiEnabled').checked,
        automatic: $('#aiAuto').checked, model: $('#aiModel').value.trim(), daily_limit: Number($('#aiLimit').value),
      });
      if (generation !== settingsGeneration) return;
      setState(next);
      feedback.textContent = { load: '', test: '连接成功。测试只发送了模拟问题。',
        save: state.enabled ? '设置已保存，可点击「测试连接」。' : '云端 AI 已关闭。' }[action];
    } catch (error) {
      if (generation !== settingsGeneration) return;
      if (action === 'load') {
        setState(null);
        $('#aiProvider').textContent = '无法读取 AI 设置，请重新打开。';
      }
      feedback.className = 'caution';
      feedback.textContent = error.message;
    } finally {
      if (generation === settingsGeneration) fields.disabled = !state?.configured;
    }
  }

  $('#aiSettings').onclick = () => {
    $('#aiDialog').showModal();
    settings();
  };
  $('#aiForm').oninput = () => {
    updateForm();
    feedback.className = '';
    feedback.textContent = $('#testAI').disabled && $('#aiEnabled').checked ? '保存设置后可测试连接。' : '';
  };
  $('#aiForm').onsubmit = event => {
    event.preventDefault();
    if (!fields.disabled) settings('save');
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
