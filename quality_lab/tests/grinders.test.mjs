import test from 'node:test';
import assert from 'node:assert/strict';
import { createGrinderPicker } from '../ui/grinders.js';

function picker(request) {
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
  const open = createGrinderPicker({ $, element, request, source: () => 'lab' });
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
