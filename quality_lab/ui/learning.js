import { priorities } from './overview.js';

const statusLabels = {
  collecting: '收集评分', uniform: '评分全部相同', validating: '验证中', weak: '信号不足', ready: '已通过门槛',
  distant: '相似萃取不足', incomplete: '本杯数据不足',
};
const gapDefinitions = [
  ['unrated_eligible', '未评分的合格萃取', (row) => row.eligible && row.rating == null],
  ['missing_batch', '缺少豆批次', (row) => row.eligible && !row.batch],
  ['missing_grinder', '缺少磨豆机', (row) => row.eligible && !row.grinder],
  ['missing_dial', '缺少刻度', (row) => row.eligible && !row.setting],
  ['no_offset_time', '时间缺少时区', (row) => row.eligible && !row.local_time],
  ['missing_measured_dose', '粉量未实测', (row) => row.eligible && !['manual', 'annotation'].includes(row.dose_source)],
  ['missing_measured_yield', '液重未实测', (row) => row.eligible && row.yield_g == null],
  ['stale', '标注待复核', (row) => row.state === 'stale'],
];

export function statusLabel(status) {
  return statusLabels[status] || '暂时无法评估';
}

export function validationText(validation) {
  if (!validation) return '尚未进入历史验证';
  const { count, minimum, wins, mae, median_mae } = validation;
  const progress = '历史验证 ' + count + ' 杯，至少需要 ' + minimum + ' 杯。';
  if (!count) return progress + '请按萃取顺序保存新评分。';
  return progress + '其中 ' + wins + ' 杯优于历史中位数。平均绝对误差 ' + mae + ' 分，中位数基线 ' + median_mae + ' 分。';
}

export function tuningText(tuning) {
  return '按豆批次、磨豆机和刻度共统计 ' + tuning.groups + ' 组，其中 ' + tuning.groups_with_minimum
    + ' 组满 ' + tuning.min_group + ' 杯。实际调参时，两组需只改变一个参数、时间重叠且各有至少 '
    + tuning.min_group + ' 杯有效评分。候选组的评分中位数须高出至少 ' + tuning.median_gain
    + ' 分，并通过 Fisher 检验（α=' + tuning.alpha + '，按候选组数校正）。';
}

export function gapRows(gaps, sourceIds = []) {
  const unconfirmed = new Set(sourceIds);
  const definitions = [...gapDefinitions, ['source_enjoyment_unconfirmed', 'Decaid 喜好分待确认',
    row => row.eligible && row.rating == null && unconfirmed.has(row.source_shot_id)]];
  return definitions.map(([key, label, predicate]) => ({ key, label, count: gaps[key] ?? 0, predicate }));
}

export function learning({ $, element, entry, button, title, details, show, taste, records, go }) {
  const body = $('#learningBody');

  function section(heading, note) {
    const card = element('section', null, 'card');
    card.append(element('h2', heading));
    if (note) card.append(element('p', note, 'small'));
    return card;
  }

  function profileCard(item, minimum) {
    const card = section(item.profile_display);
    card.title = item.profile;
    card.append(element('p', '下一杯 · ' + statusLabel(item.next.status) + ' · ' + item.next.samples + ' 杯有效评分'));
    if (item.next.samples < minimum) {
      card.append(element('p', '还需 ' + (minimum - item.next.samples) + ' 杯有效评分才能开始验证。', 'small'));
    }
    if (item.local_rated) card.append(element('p', item.local_rated + ' 杯评分缺少时区，单独统计。', 'small'));
    card.append(element('p', validationText(item.next.validation), 'small'));
    if (item.reference) {
      const reference = element('p', '参照杯 ' + item.reference.source_shot_id + '：' + statusLabel(item.reference.status)
        + '，之前 ' + item.reference.samples + ' 杯', 'small');
      card.append(reference);
      card.append(button('查看参照杯', () => show({ source_shot_id: item.reference.source_shot_id }), 'link'));
    }
    return card;
  }

  function nextSteps(items) {
    const queue = priorities(items).slice(0, 3);
    const card = section('优先品饮', queue.length ? '选择一杯，记录评分和口感。' : '暂无待品饮的萃取。');
    const list = element('div', null, 'labList');
    for (const { row, reasons } of queue) {
      list.append(entry(title(row), reasons.join(' · ') || details(row), () => taste(row)));
    }
    card.append(list);
    return card;
  }

  function tuning(data) {
    const card = section('个人调参条件', tuningText(data.tuning));
    card.append(button('打开调参实验', () => go('trials'), 'primary'));
    return card;
  }

  function gaps(data, payload) {
    const card = section('数据缺口', '每项列出对应的萃取，点击可逐杯补录或品饮。');
    for (const { label, count, predicate } of gapRows(payload.gaps, payload.source_enjoyment_ids)) {
      const row = element('div', null, 'gapRow');
      row.append(element('span', label + ' ' + count));
      if (count) {
        const rows = data.items.filter(predicate);
        row.append(button('查看', () => records(label, rows, show, details), 'link'));
      }
      card.append(row);
    }
    card.append(button('批量补录豆批次和刻度', () => go('organize'), 'link'));
    return card;
  }

  function draw(data, payload) {
    if (!payload) return;
    const actions = element('div', null, 'learningActions');
    actions.append(nextSteps(data.items), tuning(payload), gaps(data, payload));
    body.replaceChildren(actions);
    if (payload.profiles.length) {
      const note = element('p', '同配方至少 ' + payload.minimum + ' 杯有效评分后开始历史验证。'
        + '至少 70% 的验证结果要优于历史中位数，平均绝对误差至少降低 20% 且减少 0.2 分。实际预测还需找到足够的相似萃取。', 'small');
      note.classList.add('learningGate');
      body.append(note);
    }
    for (const item of payload.profiles) body.append(profileCard(item, payload.minimum));
    if (!payload.profiles.length) body.append(section('暂无可学习的萃取', '同步历史并确认评分后，这里会显示各配方的进度。'));
  }

  return { draw };
}
