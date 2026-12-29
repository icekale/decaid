export const fmt = (n, unit = '', digits = 1) => Number.isFinite(n) ? +n.toFixed(digits) + unit : '—';
export const percent = n => n == null ? '—' : fmt(n * 100, '%');
export const doseLabels = { manual: '实测粉量', annotation: '标注粉量', target: '目标粉量' };
export function date(stamp, timeZone = globalThis.document?.documentElement.dataset.timezone) {
  if (!stamp) return '时间未知';
  if (timeZone && /(?:Z|[+-][0-9]{2}:?[0-9]{2})$/i.test(stamp) && Number.isFinite(Date.parse(stamp))) {
    return new Date(stamp).toLocaleString('sv-SE', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit',
      hourCycle: 'h23', hour: '2-digit', minute: '2-digit' });
  }
  return stamp.replace('T', ' ').slice(0, 16);
}

export const unavailable = {
  maintenance: ['维护或测试记录', '请选择一杯咖啡萃取。'],
  unknown_profile: ['缺少配方名称', '无法确定同配方历史。'],
  unknown_time: ['萃取时间未知', '无法确定哪些萃取早于本杯。'],
  stale: ['本杯待复核', '原记录已变化，请核对并重新保存标注。'],
  deleted: ['源端已删除', '仅保留本地历史供查阅。'],
  excluded: ['本杯已排除', '请选取未标注或已纳入分析的萃取。'],
  issues: ['本杯有数据问题', '请查看本地标注中的数据问题。'],
  incomplete: ['本杯数据不足', '请检查萃取时长、压力、流量、冲煮头温度和标注液重。'],
  unsupported: ['请选择意式萃取', '当前配方类型不适用意式调参规则。'],
  interrupted: ['先检查萃取中断原因', '这次萃取异常结束，请检查机器和连接后再试。'],
  refresh: ['请刷新历史', '标注已保存，重新加载后可查看最新分析。'],
};

export function weightGap(current) {
  if (!current?.yield_g || !current.target_yield) return '';
  const gap = current.yield_g - current.target_yield;
  const name = current.yield_source === 'manual' ? '实测液重' : '标注液重';
  const difference = gap === 0 ? '与目标相同' : (gap > 0 ? '多 ' : '少 ') + fmt(Math.abs(gap), ' g', 2);
  return name + ' ' + fmt(current.yield_g, ' g', 2) + '，目标 ' + fmt(current.target_yield, ' g', 2) + '，' + difference + '。';
}

export function adviceCopy(advice) {
  const { status, current, control, alternative, parameter, suggested, missing, minimum, candidates } = advice;
  const labels = { batch: '豆名或批次', grinder: '磨豆机', grind: '研磨刻度', dose: '粉量',
    temperature: '配方温度', target_yield: '目标液重', yield_g: '本杯液重' };
  const names = missing?.map(key => labels[key]).join('、');
  const reasons = {
    ...unavailable,
    preparation: ['先检查布粉和压粉', '你标记了喷溅、通道效应或出液不均。先保持原参数，均匀布粉、水平压粉后复测。'],
    yield: ['先核对目标液重', weightGap(current) + '核对秤的归零、停机时机和杯中液重，再用相同参数复测。'],
    conflict: ['请核对出液速度', '本杯同时标记了出液过快和过慢，请核对后重新保存。'],
    finer: ['研磨调细一小步', '你标记了出液偏快。保持粉量、温度和目标液重，试做后记录时长和口感。'],
    coarser: ['研磨调粗一小步', '你标记了出液偏慢或堵塞。保持粉量、温度和目标液重，试做后记录时长和口感。'],
    missing: ['先补齐本杯参数', '还缺' + names + '。如果记得出液过快或过慢，也可在「风味与萃取观察」中标注并保存。'],
    collecting: ['继续记录单项调整', '此前同参数有效评分有 ' + control?.count + ' 杯。请分别为原参数和只改一项的参数各记录至少 ' + minimum + ' 杯评分。'],
    separated: ['两组萃取时间没有重叠', '豆龄和操作习惯可能随时间变化。请在相近的时段交替记录两种设置。'],
    hold: ['先沿用本杯参数', '比较了 ' + candidates + ' 组其他设置，评分差异尚未通过筛选。'],
  };
  if (status !== 'trial') {
    const [title, detail] = reasons[status];
    return { title, detail, names };
  }
  const units = { grind: '', dose: ' g', temperature: ' °C' };
  const format = value => parameter === 'grind' ? value : fmt(value, units[parameter], 2);
  const before = format(current[parameter]);
  const after = format(suggested);
  const dose = doseLabels[current.dose_source];
  const label = { temperature: '首段温度', dose, grind: '研磨刻度' }[parameter];
  const summary = group => group.count + ' 杯 · 中位数 ' + fmt(group.median, ' 分', 2);
  const title = label + ' ' + after + ' 的历史评分较高';
  const detail = '两组评分中位数相差 ' + fmt(alternative.median - control.median, ' 分', 2)
    + '。豆龄和手法也会影响口味，实际效果需品尝确认。';
  const pairs = [[label + ' ' + before, summary(control)], [label + ' ' + after, summary(alternative)]];
  return { title, detail, pairs };
}

export function predictionCopy(prediction) {
  const { status, samples, minimum, score, validation } = prediction;
  const reasons = {
    ...unavailable,
    collecting: ['还差 ' + (minimum - samples) + ' 杯评分', '在「本地标注」选择「纳入分析」，填写总体评分并保存。积累 ' + minimum + ' 杯有效评分后开始验证。'],
    ready: [fmt(score) + ' / 10', '根据下方 5 杯相似萃取的评分估算。选择其中一杯可对比曲线。'],
    uniform: ['历史评分相同', '需要有差异的评分才能学习你的偏好。'],
    validating: ['等待更多验证样本', '按萃取顺序标注新记录，至少需要 ' + validation?.minimum + ' 杯可验证的萃取。'],
    weak: ['暂不显示预测分', '模型相对历史中位数的改善还不够稳定。即使有偏好规律，也可能需要更多品饮记录。'],
    distant: ['相似萃取不足', '本杯与已评分的样本差异较大，暂时找不到足够的近似记录。'],
  };
  return reasons[status];
}
