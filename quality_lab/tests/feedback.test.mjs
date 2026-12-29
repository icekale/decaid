import test from 'node:test';
import assert from 'node:assert/strict';
import { priorities } from '../ui/overview.js';
import { preferenceFields, stalePreference, mergeFeedback, tastingLabel, setupValues, discardStaleSetup } from '../ui/feedback.js';
import { changeSummary, sessionSummary } from '../ui/sessions.js';

const previous = { source_shot_id: 'a/b', current_revision_id: 9 };
const earlier = { preference: 'same', previous_shot_id: 'a/b', previous_revision_id: 9 };

test('categorical completion leaves the tasting queue and preserves explicit numeric zero', () => {
  const row = { eligible: true, rating: null, satisfaction: 'happy', flags: [] };
  assert.deepEqual(priorities([row]), []);
  assert.equal(tastingLabel(row), '满意');
  assert.equal(tastingLabel({ ...row, rating: 0 }), '满意 · 0 分');
});

test('a changed predecessor never inherits a draft comparison after a conflict', () => {
  assert.deepEqual(preferenceFields('same', previous), earlier);
  const latest = { review: { rating: 0, repeat: false, note: 'keep' }, session: { previous } };
  const draft = { ...earlier, satisfaction: 'happy' };
  assert.deepEqual(mergeFeedback({}, draft, latest), { ...latest.review, ...draft });
  latest.session.previous = { ...previous, current_revision_id: 10 };
  assert.deepEqual(mergeFeedback({}, draft, latest), { ...latest.review, satisfaction: 'happy' });
  assert.deepEqual(mergeFeedback(earlier, {}, { ...latest, review: earlier }), {});
});

test('a stale comparison stays separate from the new choice, even after a split or retry', () => {
  const saved = { ...earlier, rating: 0, repeat: false };
  const next = { ...previous, current_revision_id: 10 };
  assert.equal(stalePreference(saved, previous), undefined);
  assert.equal(stalePreference({}, null), undefined);
  assert.deepEqual(stalePreference(saved, null), earlier);
  assert.deepEqual(stalePreference(saved, next), earlier);
  const latest = { review: saved, session: { previous: next } };
  const cleared = { rating: 0, repeat: false, satisfaction: 'happy' };
  assert.deepEqual(mergeFeedback(saved, cleared, latest), cleared);
  const replaced = { ...cleared, ...preferenceFields('current', next) };
  assert.deepEqual(mergeFeedback(saved, replaced, latest), replaced);
});

test('editable setup suggestions fill blanks without mixing grinder settings', () => {
  const defaults = { grinder: 'K6', grind_setting: '44', dose_g: 18, coffee_batch: 'A' };
  assert.deepEqual(setupValues(defaults, { grinder: 'B', dose_g: '17' }), { coffee_batch: 'A' });
  assert.deepEqual(setupValues(defaults, { coffee_batch: 'B' }), {});
  assert.deepEqual(setupValues({ dose_g: 18 }, { coffee_batch: 'B' }, 'A'), {});
  assert.deepEqual(setupValues({ grind_setting: '44' }, { grinder: 'K6' }, 'A', 'K6'), { grind_setting: '44' });
  assert.deepEqual(setupValues({ grind_setting: '44' }, { grinder: 'ZP6' }, 'A', 'K6'), {});
  assert.deepEqual(setupValues(defaults, { grind_setting: '42' }), { grinder: 'K6', dose_g: 18, coffee_batch: 'A' });
});

test('discard stale copies while preserving manual edits including zero', () => {
  const copy = { token: 'one', values: { coffee_batch: 'A', grind_setting: '1', dose_g: 18 } };
  const draft = { ...copy.values, grind_setting: '0', rating: 0 };
  assert.equal(discardStaleSetup(copy, draft, { session: { setup_token: 'two' } }), true);
  assert.deepEqual(draft, { grind_setting: '0', rating: 0 });
});

test('session summaries count confirmed dial changes and distinguish feedback from satisfaction', () => {
  const a = { grinder: 'K6', setting: '2', duration_seconds: 20, rating: 0 };
  const b = { ...a, setting: '2.0', rating: null, satisfaction: 'happy' };
  const c = { ...b, setting: '3', duration_seconds: 25, satisfaction: 'fair' };
  assert.equal(changeSummary(a, b), '');
  assert.equal(sessionSummary([a, b, c]), '刻度调整 1 次 · 首末时长 20 → 25 s · 满意及以上 1/2 杯');
  assert.equal(sessionSummary([a, { ...c, duration_seconds: null, inferred_grind: true, satisfaction: null }]), '');
});

test('session changes compare adjacent measured values only', () => {
  const a = { setting: '2', grinder: 'K6', dose_g: 18, dose_source: 'target', duration_seconds: 20, yield_g: 35 };
  const b = { ...a, setting: '3', dose_source: 'manual', dose_g: 17, duration_seconds: 22, yield_g: null };
  assert.equal(changeSummary(a, b), '刻度 2 → 3 · 时长 +2 s');
  assert.equal(changeSummary(a, { ...b, inferred_grind: true }), '时长 +2 s');
});
