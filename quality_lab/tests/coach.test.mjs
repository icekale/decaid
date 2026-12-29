import test from 'node:test';
import assert from 'node:assert/strict';
import { shotRequest, createCoach, createConversation, filterModels } from '../ui/coach.js';

function setupForm(request) {
  const fields = new Map();
  function $(selector) {
    if (!fields.has(selector)) fields.set(selector, {
      value: '', setAttribute() {}, removeAttribute() {}, replaceChildren() {}, addEventListener() {}, reportValidity: () => true,
    });
    return fields.get(selector);
  }
  const coach = createCoach({ $, request, onChange() {} });
  return { $, coach };
}

test('entering the key first preserves it and requires confirmation before using a different address', async t => {
  const state = { base_url: 'https://first.invalid/v1', enabled: false, configured: false };
  const calls = [];
  const { $, coach } = setupForm(async (_, options) => {
    if (options) calls.push(JSON.parse(options.body));
    return state;
  });
  await coach.settings();
  const form = $('#aiForm');
  $('#aiEnabled').checked = true;
  $('#aiKey').value = 'draft-key';
  form.oninput({ target: $('#aiKey') });
  $('#aiBaseUrl').value = 'https://second.invalid/v1';
  form.oninput({ target: $('#aiBaseUrl') });
  assert.equal($('#aiKey').value, 'draft-key');
  assert.equal($('#aiEnabled').checked, true);
  const original = globalThis.confirm;
  t.after(() => {
    if (original === undefined) delete globalThis.confirm;
    else globalThis.confirm = original;
  });
  globalThis.confirm = () => false;
  $('#pickModel').onclick();
  form.onsubmit({ preventDefault() {} });
  assert.equal(calls.length, 0);
  globalThis.confirm = message => message.includes('https://second.invalid/v1');
  form.onsubmit({ preventDefault() {} });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].api_key, 'draft-key');
  assert.equal(calls[0].base_url, 'https://second.invalid/v1');
});

test('retry recovers a failed settings load and changing the saved provider requires new consent', async () => {
  let offline = true;
  const { $, coach } = setupForm(async () => {
    if (offline) throw new Error('offline');
    return { base_url: 'https://first.invalid/v1', enabled: true, automatic: true, configured: true };
  });
  await coach.settings();
  assert.equal($('#retryAI').hidden, false);
  offline = false;
  await $('#retryAI').onclick();
  assert.equal($('#retryAI').hidden, true);
  assert.equal($('#aiForm fieldset').disabled, false);
  for (const base of ['https://first.invalid/v1/', 'https://second.invalid/v1']) {
    $('#aiBaseUrl').value = base;
    $('#aiForm').oninput({ target: $('#aiBaseUrl') });
    assert.equal($('#aiEnabled').checked, base.endsWith('/'));
    assert.equal($('#aiAuto').checked, base.endsWith('/'));
  }
});

test('switching to HTTP requires a fresh key and shows how it will be sent', async () => {
  const { $, coach } = setupForm(async () => ({ base_url: 'https://first.invalid/v1', enabled: true, configured: true }));
  await coach.settings();
  const address = $('#aiBaseUrl');
  address.value = 'http://first.invalid/v1';
  $('#aiForm').oninput({ target: address });
  assert.equal($('#aiEnabled').checked, false);
  assert.equal($('#aiKey').required, true);
  assert.match($('#aiKeyHint').textContent, /重新填写/);
  assert.match($('#aiKeyHint').textContent, /明文/);
  address.value = 'https://first.invalid/v1';
  $('#aiForm').oninput({ target: address });
  assert.doesNotMatch($('#aiKeyHint').textContent, /明文/);
});

test('an existing uppercase HTTPS provider accepts the normalized scheme without losing the key', async () => {
  const { $, coach } = setupForm(async () => ({ base_url: 'HTTPS://first.invalid/ModelAPI/v1', enabled: true, configured: true }));
  await coach.settings();
  const address = $('#aiBaseUrl');
  assert.equal(address.value, 'https://first.invalid/ModelAPI/v1');
  address.value = 'Https://first.invalid/ModelAPI/v1/';
  $('#aiForm').oninput({ target: address });
  assert.equal($('#aiEnabled').checked, true);
  assert.equal($('#aiKey').required, false);
});

test('HTTP scheme casing keeps the same provider while switching to HTTPS requires a new key', async () => {
  const { $, coach } = setupForm(async () => ({ base_url: 'http://[::1]:8000/v1', enabled: true, configured: true }));
  await coach.settings();
  const address = $('#aiBaseUrl');
  address.value = 'HTTP://[::1]:8000/v1/';
  $('#aiForm').oninput({ target: address });
  assert.equal($('#aiEnabled').checked, true);
  assert.equal($('#aiKey').required, false);
  address.value = 'https://[::1]:8000/v1';
  $('#aiForm').oninput({ target: address });
  assert.equal($('#aiEnabled').checked, false);
  assert.equal($('#aiKey').required, true);
});

test('model picker matches substrings of either name or ID and keeps manual entry available', () => {
  const models = [
    { id: 'openai/gpt-4.1', name: '通用模型' },
    { id: 'vendor/other:free', name: 'Coffee Chat' },
    { id: 'a/fast' },
  ];
  assert.deepEqual(filterModels(models, ''), models);
  assert.deepEqual(filterModels(models, ' PT-4 '), [models[0]]);
  assert.deepEqual(filterModels(models, '模型'), [models[0]]);
  assert.deepEqual(filterModels(models, 'fee c'), [models[1]]);
  assert.deepEqual(filterModels(models, 'other:free'), [models[1]]);
  assert.deepEqual(filterModels(models, 'manual'), []);
});

const view = {
  source_instance: 'lab', source_shot_id: '1', current_revision_id: 5, version: 3,
  baseline: { window: 10, accepted_only: true, shots: [{ notes: 'private' }] },
  review: { note: 'private' }, shot: { measurements: [1, 2] },
};

test('cloud requests identify a saved snapshot and the displayed settings only', () => {
  assert.deepEqual(shotRequest(view, 7), {
    source_instance: 'lab', source_shot_id: '1', current_revision_id: 5, version: 3,
    window: 10, accepted_only: true, ai_version: 7,
  });
});

test('only the last four successful cloud exchanges are sent for context', async () => {
  const sent = [];
  const chat = createConversation(async body => {
    sent.push(body);
    if (body.question === 'fail') throw new Error('offline');
    return { answer: { text: '答' + body.question, evidence: [{ id: 'private' }] } };
  });
  for (let n = 0; n < 5; n++) await chat.ask(view, 7, String(n));
  await assert.rejects(chat.ask(view, 7, 'fail'), /offline/);
  await chat.ask(view, 7, 'follow up');
  assert.deepEqual(sent.at(-1).history, ['1', '2', '3', '4'].map(question => ({ question, answer: '答' + question })));
  chat.clear();
  await chat.ask(view, 8, 'again');
  assert.deepEqual(sent.at(-1).history, []);
});

test('a pending question cannot be sent twice or resurrect a reset conversation', async () => {
  let finish;
  const chat = createConversation(body => new Promise(resolve => {
    assert.deepEqual(body.history, []);
    finish = resolve;
  }));
  const old = chat.ask(view, 7, 'first');
  assert.equal(chat.busy(), true);
  assert.equal(await chat.ask(view, 7, 'duplicate'), null);
  chat.clear();
  const resolveOld = finish;
  const next = chat.ask(view, 7, 'new');
  resolveOld({ answer: { text: 'stale' } });
  assert.equal(await old, null);
  assert.equal(chat.busy(), true);
  finish({ answer: { text: 'new' } });
  assert.equal((await next).answer.text, 'new');
  assert.equal(chat.busy(), false);
});

test('a failed reply from a previous shot cannot switch the new conversation to local mode', async () => {
  let reject;
  const chat = createConversation(() => new Promise((_, fail) => { reject = fail; }));
  const pending = chat.ask(view, 7, 'first');
  chat.clear();
  reject(new Error('offline'));
  assert.equal(await pending, null);
});
