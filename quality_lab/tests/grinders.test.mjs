import test from 'node:test';
import assert from 'node:assert/strict';
import { createGrinderPicker, setupGrinder, omitGrinderDefaults, applySetup } from '../ui/grinders.js';
import { dialNames } from '../ui/catalog.js';

const transfer = {
  format: 'trace-pro-dial', version: 1, source: 'trace-pro', notes: ['private'],
  memory: {
    people: [{ name: '人名', bag: ' 日晒 ' }, { bag: '日晒' }, { bag: 'x'.repeat(121) }, { bag: 'a\nb' }],
    mills: [{ name: '手磨', setting: '6' }, { name: '手磨' }, { name: 'K6' }, { name: 123 }],
  },
};

test('Trace Pro backups expose only valid, distinct bag or model names', () => {
  assert.deepEqual(dialNames(transfer, 'bean'), ['日晒']);
  assert.deepEqual(dialNames({ ...transfer, source: 'trace-pro-ai' }, 'grinder'), ['手磨', 'K6']);
  assert.deepEqual(dialNames({ ...transfer, memory: null }, 'bean'), []);
  for (const invalid of [null, { ...transfer, version: 2 }, { ...transfer, source: 'other' }, { ...transfer, format: null }]) {
    assert.throws(() => dialNames(invalid, 'bean'));
  }
});

function grinderForm(grinder = '', setting = '') {
  const message = {}, confirm = {}, defaultLabel = {};
  const hint = { querySelector: selector => selector === 'button' ? confirm : message };
  function input(value) {
    return { value, dataset: {}, dispatchEvent(event) { this.oninput(event); } };
  }
  const elements = { grinder: input(grinder), grind_setting: input(setting) };
  return Object.assign(new EventTarget(), {
    elements, hint, message, confirm, defaultLabel,
    querySelector: selector => selector === '.grinderDefault' ? defaultLabel : hint,
  });
}

const bean = { grinder_default: true, grinder: 'K6', previous_grind_settings: { K6: '3,50', C40: '0' } };

test('a score alone keeps the previous dial separate and one tap can confirm it', () => {
  const form = grinderForm();
  setupGrinder(form, bean);
  assert.equal(form.elements.grinder.value, 'K6');
  assert.equal(form.elements.grind_setting.value, '3,50');
  assert.equal(form.hint.hidden, false);
  assert.match(form.message.textContent, /上次刻度.*3,50/);
  const draft = { grinder: 'K6', grind_setting: '3,50', rating: 8 };
  const scoreOnly = { ...draft };
  omitGrinderDefaults(form, bean, scoreOnly);
  assert.deepEqual(scoreOnly, { rating: 8 });
  form.confirm.onclick();
  omitGrinderDefaults(form, bean, draft);
  assert.deepEqual(draft, { grind_setting: '3,50', rating: 8 });
});

test('undo and switching grinders release a confirmed setting and update the default label', () => {
  const form = grinderForm();
  setupGrinder(form, bean);
  assert.match(form.defaultLabel.textContent, /默认磨豆机 K6/);
  form.confirm.onclick();
  assert.match(form.confirm.textContent, /撤销/);
  form.confirm.onclick();
  const draft = { grind_setting: '3,50' };
  omitGrinderDefaults(form, bean, draft);
  assert.deepEqual(draft, {});
  form.confirm.onclick();
  applySetup(form, { grinder: 'C40' });
  assert.equal(form.defaultLabel.hidden, true);
  assert.equal(form.elements.grind_setting.value, '0');
  assert.equal(form.elements.grind_setting.dataset.previous, '0');
  applySetup(form, { grinder: 'K6' });
  assert.equal(form.defaultLabel.hidden, false);
});

test('a picker change swaps only untouched settings and handles unknown names and cleared values', () => {
  const form = grinderForm();
  setupGrinder(form, { ...bean, grinder_default: false });
  const { grinder, grind_setting: dial } = form.elements;
  assert.equal(dial.value, '3,50');
  for (const [name, expected] of [['C40', '0'], ['other', ''], ['toString', ''], ['K6', '3,50']]) {
    grinder.value = name;
    grinder.oninput();
    assert.equal(dial.value, expected);
    assert.equal(form.hint.hidden, !expected);
  }
  dial.value = 'A';
  dial.oninput();
  grinder.value = 'C40';
  grinder.oninput();
  assert.equal(dial.value, 'A');
  assert.equal(form.hint.hidden, true);
  dial.value = '';
  dial.oninput();
  assert.equal(dial.value, '');
});

test('a saved edit or copied setup wins over suggestions, including the same dial text', () => {
  const form = grinderForm('C40', '9');
  setupGrinder(form, bean);
  assert.equal(form.elements.grind_setting.value, '9');
  assert.equal(form.hint.hidden, true);
  form.elements.grind_setting.value = '';
  setupGrinder(form, bean);
  assert.equal(form.elements.grind_setting.value, '0');
  applySetup(form, { grinder: 'K6' });
  assert.equal(form.elements.grind_setting.value, '3,50');
  const draft = { grinder: 'C40', grind_setting: '0' };
  applySetup(form, draft);
  omitGrinderDefaults(form, bean, draft);
  assert.deepEqual(draft, { grinder: 'C40', grind_setting: '0' });
  assert.equal(form.elements.grind_setting.value, '0');
});

function picker(request, onLinked) {
  const fields = new Map();
  function element(tag, textContent) {
    return {
      textContent, value: '', children: [],
      setAttribute() {},
      append(...nodes) { this.children.push(...nodes); },
      replaceChildren(...nodes) { this.children = nodes; },
      showModal() { this.open = true; },
      close() { this.open = false; },
    };
  }
  function $(selector) {
    if (!fields.has(selector)) fields.set(selector, element());
    return fields.get(selector);
  }
  const open = createGrinderPicker({ $, element, request, source: () => 'lab', onLinked });
  const input = new EventTarget();
  input.value = '';
  return { $, input, open };
}

const catalog = { source_instance: 'lab', items: [
  { name: 'K6', count: 1, favorite: true }, { name: '手磨 ZP6', count: 0, favorite: false },
] };

test('search and manage favorites without touching the draft until selection', async () => {
  const writes = [];
  const { $, open, input } = picker(async (url, options) => {
    if (options) writes.push(JSON.parse(options.body));
    return catalog;
  });
  let edits = 0;
  input.addEventListener('input', event => { if (event.bubbles) edits++; });
  await open(input);
  const find = $('#grinderName');
  find.value = ' zp ';
  find.oninput();
  const list = $('#grinderList');
  assert.equal(list.children.length, 1);
  await list.children[0].children[1].onclick();
  assert.deepEqual(writes, [{ source_instance: 'lab', name: '手磨 ZP6', favorite: true }]);
  assert.equal(edits, 0);
  list.children[0].children[0].onclick();
  assert.equal(input.value, '手磨 ZP6');
  assert.equal(edits, 1);
  assert.equal($('#grinderPicker').open, false);
});

test('automatically shared grinders are marked and selectable without importing a file', async () => {
  const { $, open, input } = picker(async () => ({
    ...catalog, items: [{ name: '手磨', count: 0, favorite: false, dial: true }],
  }));
  await open(input);
  const choice = $('#grinderList').children[0].children[0];
  assert.match(choice.children[0].textContent, /AI 调豆助手/);
  choice.onclick();
  assert.equal(input.value, '手磨');
});

test('choosing an exported grinder only fills the search until saved, late files are ignored', async t => {
  globalThis.Option = class {
    constructor(text, value) { Object.assign(this, { text, value }); }
  };
  t.after(() => { delete globalThis.Option; });
  const writes = [];
  const { $, open, input } = picker(async (url, options) => {
    if (options) writes.push(JSON.parse(options.body));
    return { ...catalog, items: [{ name: 'C40', count: 0, favorite: false, decaid: true }] };
  });
  await open(input);
  assert.match($('#grinderList').children[0].children[0].children[0].textContent, /Decaid/);
  const file = $('#grinderImport input');
  const select = $('#grinderImport select');
  file.files = [{ size: 200, text: async () => JSON.stringify(transfer) }];
  await file.onchange();
  assert.deepEqual(select.children.map(item => item.value), ['', '手磨', 'K6']);
  assert.equal($('#grinderName').value, '');
  select.value = '手磨';
  select.onchange();
  assert.equal($('#grinderName').value, '手磨');
  assert.equal(input.value, '');
  assert.deepEqual(writes, []);
  let resolve;
  file.files = [{ size: 200, text: () => new Promise(done => { resolve = done; }) }];
  const reading = file.onchange();
  $('#grinderPicker').close();
  await open(input);
  resolve(JSON.stringify(transfer));
  await reading;
  assert.equal(select.hidden, true);
  assert.equal($('#grinderName').value, '');
});

test('a previous dialog response and a different source cannot populate the new picker', async () => {
  let finish;
  const earlier = new Promise(resolve => { finish = resolve; });
  const replies = [earlier, { ...catalog, source_instance: 'other' }];
  const { $, open, input } = picker(() => replies.shift());
  const first = open(input);
  $('#grinderPicker').close();
  await open(input);
  finish(catalog);
  await first;
  assert.equal($('#grinderList').children.length, 0);
  assert.match($('#grinderStatus').textContent, /来源/);
});

test('a manual entry can be saved in place without filtering out other models or editing the form', async () => {
  const { $, open, input } = picker(async (url, options) => {
    if (!options) return catalog;
    const change = JSON.parse(options.body);
    assert.deepEqual(change, { source_instance: 'lab', name: '新机', favorite: true });
    return { ...catalog, items: [{ name: change.name, favorite: true, count: 0 }, ...catalog.items] };
  });
  input.value = ' 新机 ';
  await open(input);
  const list = $('#grinderList');
  assert.equal(list.children.length, 3);
  const [current, save] = list.children[0].children;
  assert.equal(current.textContent, '新机');
  assert.equal(current.children[0].textContent, '当前填写');
  const saving = save.onclick();
  assert.equal($('#grinderPicker [data-close]').disabled, true);
  await saving;
  assert.equal($('#grinderPicker [data-close]').disabled, false);
  assert.equal(list.children.length, 3);
  assert.equal(list.children[0].children[1].textContent, '移出常用');
  assert.equal(input.value, ' 新机 ');
});

test('failed add keeps the draft and typed name until a successful retry', async () => {
  let fail = true;
  const { $, open, input } = picker(async (url, options) => {
    if (options && fail) throw new TypeError('offline');
    return catalog;
  });
  input.value = 'K6';
  await open(input);
  const find = $('#grinderName');
  find.value = ' 新机 ';
  find.oninput();
  const submit = () => $('#grinderForm').onsubmit({ preventDefault() {} });
  await submit();
  assert.equal(input.value, 'K6');
  assert.equal(find.value, ' 新机 ');
  assert.equal($('#grinderPicker').open, true);
  fail = false;
  await submit();
  assert.equal(input.value, '新机');
  assert.equal($('#grinderPicker').open, false);
});

test('set a first default by name, then clear it without changing the current cup', async () => {
  const writes = [];
  const { $, open, input } = picker(async (url, options) => {
    if (!options) return { source_instance: 'lab', default: null, items: [] };
    const change = JSON.parse(options.body);
    writes.push(change);
    return { ...catalog, default: change.default ? change.name : null };
  });
  input.value = '当前草稿';
  await open(input);
  const find = $('#grinderName');
  find.value = ' K6 ';
  find.oninput();
  const add = $('#newDefaultGrinder');
  assert.equal(add.hidden, false);
  await add.onclick();
  assert.equal(add.hidden, true);
  const row = $('#grinderList').children[0];
  assert.match(row.children[0].children[0].textContent, /默认/);
  assert.equal(row.children[2].textContent, '取消默认');
  await row.children[2].onclick();
  assert.equal($('#grinderList').children[0].children[2].textContent, '设为默认');
  assert.deepEqual(writes, [true, false].map(value => ({ source_instance: 'lab', name: 'K6', default: value })));
  assert.equal(input.value, '当前草稿');
  assert.equal($('#grinderPicker').open, true);
});

test('switch default from a saved profile, preserving the previous selection on failure', async () => {
  const { $, open, input } = picker(async (url, options) => {
    if (!options) return { ...catalog, default: 'K6' };
    assert.deepEqual(JSON.parse(options.body), { source_instance: 'lab', name: '手磨 ZP6', default: true });
    throw new TypeError('offline');
  });
  await open(input);
  const list = $('#grinderList');
  await list.children[1].children[2].onclick();
  assert.match($('#grinderStatus').textContent, /连接中断/);
  assert.equal(list.inert, false);
  assert.equal(list.children[0].children[2].textContent, '取消默认');
  assert.equal(input.value, '');
});

test('linking history requires confirmation and keeps the open draft intact', async () => {
  let refreshed = 0;
  const posts = [];
  const { $, open, input } = picker(async (url, options) => {
    if (!options) return { ...catalog, default: 'K6', history: { count: 205, token: 'preview' } };
    posts.push(JSON.parse(options.body));
    return { ...catalog, default: 'K6', linked_count: 205 };
  }, () => refreshed++);
  input.value = '手磨';
  await open(input);
  const history = $('#grinderHistory');
  assert.equal(history.hidden, false);
  assert.equal(history.open, false);
  assert.match($('#grinderHistoryCount').textContent, /205/);
  assert.match($('#grinderHistoryTarget').textContent, /K6/);
  assert.deepEqual(posts, []);
  history.open = true;
  const applying = $('#linkGrinderHistory').onclick();
  assert.equal(history.inert, true);
  await applying;
  assert.deepEqual(posts, [{ source_instance: 'lab', name: 'K6', link_history: 'preview' }]);
  assert.equal(history.hidden, true);
  assert.match($('#grinderStatus').textContent, /205/);
  assert.equal(input.value, '手磨');
  assert.equal(refreshed, 1);
});

test('a stale history preview reloads the new default and requires a fresh confirmation', async () => {
  let reads = 0;
  const { $, open, input } = picker(async (url, options) => {
    if (options) throw Object.assign(new Error(), { code: 'review_conflict' });
    const name = ++reads === 1 ? 'K6' : '手磨 ZP6';
    return { ...catalog, default: name, history: { count: reads, token: name } };
  });
  await open(input);
  $('#grinderHistory').open = true;
  await $('#linkGrinderHistory').onclick();
  assert.equal($('#grinderHistory').open, false);
  assert.match($('#grinderStatus').textContent, /重新确认/);
  assert.match($('#grinderHistoryTarget').textContent, /手磨 ZP6/);
  assert.equal($('#grinderPicker [data-close]').disabled, false);
});
