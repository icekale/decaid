import { date, fmt } from './findings.js';
import { applySetup } from './grinders.js';

export const satisfaction = { unhappy: '不满意', fair: '一般', happy: '满意', excellent: '非常满意' };
export const palate = { sour: '偏酸', bitter: '偏苦', thin: '偏薄', dry: '涩感', sweet: '甜感好', balanced: '均衡', rich: '醇厚' };
export const nextActions = { keep: '保持参数', finer: '磨细一点', coarser: '磨粗一点', later: '稍后再说' };
export const preferences = { previous: '上一杯更好', same: '差不多', current: '这一杯更好', unsure: '无法判断' };
export const comparisonKeys = ['preference', 'previous_shot_id', 'previous_revision_id'];

export function tastingLabel(review) {
  return [satisfaction[review?.satisfaction], review?.rating != null && fmt(review.rating, ' 分', 2)].filter(Boolean).join(' · ');
}

export function preferenceFields(value, previous) {
  if (!value || !previous) return {};
  return { preference: value, previous_shot_id: previous.source_shot_id, previous_revision_id: previous.current_revision_id };
}

export function matchesPrevious(review, previous) {
  return previous && review.previous_shot_id === previous.source_shot_id && review.previous_revision_id === previous.current_revision_id;
}

export function stalePreference(review, previous) {
  if (!review.preference || matchesPrevious(review, previous)) return undefined;
  return Object.fromEntries(comparisonKeys.map(key => [key, review[key]]));
}

export function staleLabel(review) {
  return '原对比杯已变化 · ' + review.previous_shot_id + '（版本 '
    + review.previous_revision_id + '）· ' + preferences[review.preference] + '。请核对偏好。';
}

export function previousLabel(previous) {
  return previous ? '对比上一杯 · ' + date(previous.shot_timestamp) + ' · ' + previous.source_shot_id : '';
}

export function mergeFeedback(base, draft, latest) {
  const merged = { ...latest.review };
  const changed = key => JSON.stringify(base[key]) !== JSON.stringify(draft[key]);
  for (const key of new Set([...Object.keys(base), ...Object.keys(draft)])) {
    if (comparisonKeys.includes(key) || (!changed(key) && latest.review)) continue;
    if (key in draft) merged[key] = draft[key];
    else delete merged[key];
  }
  if ((!latest.review || comparisonKeys.some(changed)) && (!draft.preference || matchesPrevious(draft, latest.session.previous))) {
    for (const key of comparisonKeys) delete merged[key];
    Object.assign(merged, preferenceFields(draft.preference, latest.session.previous));
  }
  return merged;
}

export function setupValues(suggestion, draft, batch = suggestion.coffee_batch, recordedGrinder) {
  if (draft.coffee_batch && draft.coffee_batch !== batch) return {};
  const values = {};
  const grinder = suggestion.grinder || recordedGrinder;
  for (const [key, value] of Object.entries(suggestion)) {
    if (key === 'grind_setting' && draft.grinder && draft.grinder !== grinder) continue;
    if (draft[key] == null || draft[key] === '') values[key] = value;
  }
  return values;
}

export function setupButton(button, form, { session, bean }, onCopy) {
  const fields = { coffee_batch: '豆批次', grinder: '磨豆机', grind_setting: '刻度', dose_g: '粉量 g' };
  const available = () => {
    const draft = Object.fromEntries(new FormData(form));
    const previous = form.elements.grind_setting.dataset.previous;
    if (previous && previous !== session.suggestion.grind_setting) delete draft.grind_setting;
    return setupValues(session.suggestion, draft, session.batch, bean.grinder);
  };
  const entries = Object.entries(available());
  button.hidden = !entries.length;
  button.textContent = '填入会话建议 · ' + entries.map(([key, value]) => fields[key] + ' ' + value).join(' · ');
  button.onclick = () => {
    const values = available();
    if (!Object.keys(values).length) return;
    applySetup(form, values);
    button.hidden = true;
    onCopy({ token: session.setup_token, values });
  };
}

export function discardStaleSetup(copy, draft, next) {
  if (!copy || copy.token === next.session.setup_token) return false;
  for (const [key, value] of Object.entries(copy.values)) {
    if (draft[key] === value) delete draft[key];
  }
  return true;
}
