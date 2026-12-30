import { date, fmt } from './findings.js';
import { dashboard } from './dashboard.js';
import { organizer } from './organize.js';
import { experiments } from './trials.js';
import { learning } from './learning.js';
import { sessions } from './sessions.js';
import { tastingLabel } from './feedback.js';

const $ = selector => document.querySelector(selector);
const titles = { overview: '萃取总览', sessions: '萃取会话', learning: '学习中心', organize: '批量整理', trials: '调参实验' };
const endpoints = { organize: 'batches', trials: 'experiments', sessions: 'experiments', learning: 'learning' };
const labels = { pending: '未标注', accepted: '已标注', excluded: '已排除', stale: '待复核' };
const origins = { manual: '手填', target: '同目标', annotation: '源注释' };

function identity({ source_shot_id, current_revision_id, version }) {
  return { source_shot_id, current_revision_id, version };
}

function title(row) {
  return [date(row.local_time), row.profile, row.bean || row.batch || '未知豆'].join(' · ');
}

function details(row) {
  const dose = row.dose_g == null ? null : fmt(row.dose_g, ' g') + '（' + origins[row.dose_source] + '）';
  const dial = row.setting && (row.inferred_grind ? '默认刻度 ' : '刻度 ') + row.setting;
  return [labels[row.state], row.batch, row.grinder || '未知磨豆机', dial, dose,
    fmt(row.yield_g, ' g'), fmt(row.duration_seconds, ' s'), tastingLabel(row)].filter(Boolean).join(' · ');
}

function matches(row, search) {
  return [title(row), details(row), row.roaster, row.coffee, row.source_shot_id].join(' ').toLowerCase().includes(search.trim().toLowerCase());
}

export function createWorkspace({ request, reviewUrl, element, notify, ready, source, selectShot, openQuick, refreshLab }) {
  let page = 'overview';
  let generation = 0;
  let writing = false;
  let loadedSource;

  function button(label, action, className) {
    const control = element('button', label, className);
    control.type = 'button';
    control.onclick = action;
    return control;
  }

  function entry(label, info, action) {
    const control = button('', action);
    control.append(element('b', label), element('small', info));
    return control;
  }

  function records(heading, rows, visit = show, detail = details) {
    const search = $('#findRecord');
    search.value = '';
    search.oninput = () => {
      const items = rows.filter(row => matches(row, search.value));
      $('#recordsTitle').textContent = heading + ' · ' + items.length + ' 杯';
      $('#recordList').replaceChildren(...items.map(row => entry(title(row), detail(row), () => {
        $('#records').close();
        visit(row);
      })));
    };
    search.oninput();
    $('#records').showModal();
  }

  function show(row) {
    return selectShot(row.source_shot_id, loadedSource);
  }

  function taste(row) {
    return openQuick(row.source_shot_id, loadedSource);
  }

  async function post(path, data) {
    return request('/api/v1/' + path, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data) });
  }

  async function submit(control, operation, alert) {
    function report(message) {
      if (alert && alert.closest('dialog').open) {
        alert.hidden = false;
        alert.textContent = message;
      } else notify(message);
    }
    if (writing || !ready()) return report('请先保存标注或等待当前操作完成，再重试。');
    writing = true;
    control.disabled = true;
    if (alert) alert.hidden = true;
    try {
      await operation();
    } catch (error) {
      report(error.code === 'review_conflict' ? '记录或操作状态已变更，请刷新后重新核对。' : error.message);
    } finally {
      control.disabled = false;
      writing = false;
    }
  }

  function display(next) {
    page = next;
    generation++;
    const picker = $('#sectionPicker');
    if (picker) picker.value = next;
    for (const tab of document.querySelectorAll('[data-page]')) {
      if (tab.dataset.page === next) tab.setAttribute('aria-current', 'page');
      else tab.removeAttribute('aria-current');
    }
    $('main').hidden = next !== 'history';
    $('#hub').hidden = next === 'history';
    $('#periods').hidden = $('#calendar').hidden = true;
    for (const section of Object.keys(titles)) $('#' + section).hidden = true;
    $('#hub h1').textContent = titles[next] || '';
    window.scrollTo(0, 0);
  }

  async function go(next) {
    if (!ready() || writing) return notify('请先保存标注或等待当前操作完成。');
    display(next);
    await refresh();
  }

  async function refresh() {
    if (page === 'history') return;
    const token = ++generation;
    const status = $('#hubStatus');
    const panel = $('#' + page);
    status.textContent = panel.hidden ? '正在读取萃取记录…' : '';
    try {
      const [data, extra] = await Promise.all([request('/api/v1/overview'),
        endpoints[page] && request('/api/v1/' + endpoints[page])]);
      if (generation !== token) return;
      if (data.source_instance !== source() || (extra && extra.source_instance !== data.source_instance)
        || (loadedSource && loadedSource !== data.source_instance)) {
        panel.hidden = true;
        throw new Error('来源已变更，请重新加载页面。');
      }
      loadedSource = data.source_instance;
      panel.hidden = false;
      pages[page].draw(data, page === 'learning' ? extra : extra?.items);
      status.textContent = data.items.length ? '' : '暂无记录，请先同步 Decaid 历史。';
    } catch (error) {
      if (generation === token) status.textContent = '读取失败。' + error.message;
    } finally {
      if (generation === token) $('#periods').hidden = $('#calendar').hidden = $('#overview').hidden;
    }
  }

  const shared = { $, element, entry, button, notify, title, details, matches, show, taste, records, identity,
    report: (row, section) => selectShot(row.source_shot_id, loadedSource, 'report', section),
    go, submit, post, refresh, refreshLab, source, reviewUrl, request, ready,
    openTrials: () => { display('trials'); return refresh(); } };
  const pages = { overview: dashboard(shared), learning: learning(shared), organize: organizer(shared),
    trials: experiments(shared) };
  pages.sessions = sessions(shared, pages.trials.choose);
  for (const tab of document.querySelectorAll('[data-page]')) tab.onclick = () => go(tab.dataset.page);
  $('#reloadHub').onclick = refresh;
  $('#goBeans').onclick = $('#editBag').onclick = () => $('#beans').click();
  const picker = $('#sectionPicker');
  if (picker) picker.onchange = event => {
    const next = event.target.value;
    if (next === 'beans' || next === 'ai') {
      event.target.value = page;
      return $('#' + (next === 'beans' ? 'goBeans' : 'aiSettings')).click();
    }
    go(next);
  };
  return { refresh, showHistory: () => display('history'), start: pages.trials.start };
}
