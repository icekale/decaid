import test from 'node:test';
import assert from 'node:assert/strict';
import { shotRequest, createConversation } from '../ui/coach.js';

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
