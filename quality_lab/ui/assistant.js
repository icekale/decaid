import { adviceCopy, date, fmt, percent, predictionCopy, unavailable, weightGap } from './findings.js';

const examples = {
  summary: ['这杯怎么样', '这杯萃取怎么样', '这杯好不好', '这次表现如何', '帮我分析一下', '萃取质量如何', '总结一下这杯', '有什么问题'],
  weight: ['液重', '粉量多少', '粉液比', '比例', '出液量比目标少多少', '萃取比例', '目标重量', '用了多少克粉', '液重差多少', '萃了多少克'],
  curve: ['萃取曲线', '流量如何', '压力偏差', '压力正常吗', '水温', '温度多少', '一致性', '时长多少秒', '萃取时间', '用了多久'],
  previous: ['对比上一杯', '和上次比', '上次有什么区别', '比上一杯慢多少', '上一次', '前一杯', '上杯有什么不同'],
  baseline: ['跟平时比', '和平时相比', '和我平时的表现比如何', '最近趋势', '我的历史基线', '偏离基线多少', '历史平均值', '最近稳定吗', '最近几杯', '比平时慢吗'],
  favorite: ['最喜欢哪杯', '我最喜欢哪一杯', '哪杯最好喝', '历史最高分', '哪次评分最高', '我喜欢的那杯', '哪杯值得复刻', '我喜欢什么咖啡', '我的偏好', '口味偏好'],
  adjust: ['下一杯怎么调', '下次应该怎么调', '如何改进', '调参建议', '研磨怎么调', '研磨度', '刻度', '磨粗还是磨细', '要不要调细', '需要调粗吗', '调温', '粉量怎么调', '怎么调', '还缺哪些参数', '下一步怎么做', '出液太快', '流速太慢'],
  predict: ['评分预测', '预测分', '为什么没有预测分', '打几分', '能得多少分', '还差几杯', '为什么没分', '还要多少评分', '给这杯打分', '评分准吗'],
  record: ['如何标注', '怎么标注口感', '怎么记录口感', '如何记录', '怎么评分', '怎么补录', '如何保存评分', '标注流程', '补录参数'],
  taste: ['太酸了', '喝起来有点酸', '偏酸怎么办', '苦味太重', '喝起来很苦', '太苦了怎么办', '风味', '甜感', '口感如何', '口味', '酸度', '苦涩', '什么味道'],
  help: ['天气怎么样', '你是谁', '你能做什么', '今天怎么样'],
};

function terms(phrase) {
  phrase = phrase.replace(/为什么|请问|请帮我|麻烦你|能不能|可不可以/g, '');
  const words = new Set(phrase);
  for (let i = 1; i < phrase.length; i++) words.add(phrase.slice(i - 1, i + 1));
  return words;
}

function intentIndex() {
  const phrases = [];
  const counts = new Map();
  for (const [topic, questions] of Object.entries(examples)) {
    for (const question of questions) {
      const tokens = terms(question);
      for (const word of tokens) counts.set(word, (counts.get(word) || 0) + 1);
      phrases.push({ topic, tokens });
    }
  }
  const weights = new Map();
  for (const [word, count] of counts) weights.set(word, (1 + Math.log(phrases.length / count)) ** 2);
  const norm = tokens => Math.sqrt([...tokens].reduce((sum, word) => sum + (weights.get(word) ?? 12), 0));
  for (const phrase of phrases) phrase.norm = norm(phrase.tokens);
  return question => {
    const tokens = terms(question);
    const length = norm(tokens);
    let best = 0.38;
    let match = 'help';
    for (const phrase of phrases) {
      let dot = 0;
      let bigram = false;
      for (const word of phrase.tokens) {
        if (!tokens.has(word)) continue;
        dot += weights.get(word);
        if (word.length > 1) bigram = true;
      }
      const similarity = dot / (length * phrase.norm);
      if (bigram && similarity > best) {
        best = similarity;
        match = phrase.topic;
      }
    }
    return match;
  };
}

const classify = intentIndex();

function difference(value, reference, unit) {
  const delta = value - reference;
  if (Math.abs(delta) < 0.005) return '相同';
  const direction = { s: ['短', '长'], g: ['少', '多'] }[unit] || ['低', '高'];
  return direction[Number(delta > 0)] + ' ' + fmt(Math.abs(delta), ' ' + unit, 2);
}

function measures(view) {
  const { metrics, advice: { current } } = view;
  const manual = metrics.manual_yield_g != null || metrics.manual_dose_g != null;
  const ratio = manual ? metrics.manual_ratio : metrics.ratio;
  let text = weightGap(current);
  if (!text) {
    const label = current.yield_source === 'manual' ? '实测液重' : '标注液重';
    text = current.yield_g ? label + ' ' + fmt(current.yield_g, ' g', 2) + '。' : '缺少有效液重。';
    if (current.target_yield) text += '目标液重 ' + fmt(current.target_yield, ' g', 2) + '。';
  }
  if (manual) {
    if (!ratio) return text + '请在本地标注中补齐实测粉量和液重，才能计算实测粉液比。';
    return text + '实测粉量 ' + fmt(metrics.manual_dose_g, ' g', 2) + '，实测粉液比 1∶' + fmt(ratio, '', 2) + '。';
  }
  if (!ratio) return text + '记录正数粉量和液重后可查看粉液比。';
  text += '标注粉量 ' + fmt(metrics.actual_dose_weight, ' g', 2) + '，标注粉液比 1∶' + fmt(ratio, '', 2) + '。';
  if (view.dose_matches_target) text += '标注粉量与目标相同，可能来自配方。';
  return text;
}

function history(view, previous, input, explain = false) {
  const { baseline, metrics } = view;
  const last = baseline.shots.at(-1);
  if (previous && last && /评分|几分|多少分|打分|得分|分数/.test(input)) {
    const rating = last.metrics.rating;
    const score = rating == null ? '尚未评分' : '本地评分为 ' + fmt(rating, ' 分', 2);
    return { text: '同配方上一杯（' + date(last.shot_timestamp) + '）' + score + '。', source: 'compare', id: last.source_shot_id };
  }
  if (previous && last && /研磨|刻度/.test(input)) {
    return { text: '可在双杯对比的「研磨刻度」一行查看上一杯的记录。', source: 'compare', id: last.source_shot_id };
  }
  const fields = [
    ['duration_seconds', '时长', 's', /时长|时间|快|慢|秒/],
    metrics.manual_yield_g == null ? ['actual_yield', '标注液重', 'g', /液重|重量|出液/]
      : ['manual_yield_g', '实测液重', 'g', /液重|重量|出液/],
    ['pressure_mae', '压力平均绝对偏差', 'bar', /压力/],
    ['flow_mae', '流量平均绝对偏差', 'mL/s', /流量|流速/],
  ];
  const selected = fields.filter(field => field[3].test(input));
  const lines = [];
  for (const [key, label, unit] of selected.length ? selected : fields.slice(0, 2)) {
    const stats = baseline.metrics[key];
    const reference = previous ? last?.metrics[key] : stats?.median ?? stats?.mean;
    if (reference == null || metrics[key] == null) continue;
    const basis = previous ? label : stats.count + ' 杯的' + label + (stats.median == null ? '均值' : '中位数');
    lines.push(basis + ' ' + fmt(reference, ' ' + unit, 2) + '，本杯' + difference(metrics[key], reference, unit) + '。');
  }
  const scope = baseline.accepted_only ? '同配方已纳入分析的记录' : '同配方有效记录';
  if (!lines.length) return { text: '在本杯之前的' + scope + '中，没有可比较的数据。', source: 'stats' };
  const start = previous ? '同配方上一次有效萃取在 ' + date(last.shot_timestamp) + '。' : '同配方历史中，';
  const rule = explain ? '只纳入同一来源、早于本杯的' + scope + '。每项指标满 ' + baseline.minimum + ' 杯才计算中位数。' : '';
  return { text: start + lines.join('') + rule, source: previous ? 'compare' : 'stats', id: previous ? last.source_shot_id : null };
}

function favorite(baseline) {
  const rated = baseline.shots.filter(shot => shot.metrics.rating != null);
  if (!rated.length) return { text: '当前基线里还没有已确认的评分。可以先给记得口感的历史萃取打分。', source: 'stats' };
  const best = rated.reduce((a, b) => a.metrics.rating > b.metrics.rating ? a : b);
  let text = '当前基线中有 ' + rated.length + ' 杯已评分。' + date(best.shot_timestamp) + ' 这杯得了 '
    + fmt(best.metrics.rating, ' 分', 2) + '，是其中的最高分。';
  if (best.metrics.duration_seconds) text += '当时萃取用时 ' + fmt(best.metrics.duration_seconds, ' s', 2) + '。';
  if (best.metrics.manual_ratio) text += '实测粉液比 1∶' + fmt(best.metrics.manual_ratio, '', 2) + '。';
  return { text, source: 'compare', id: best.source_shot_id };
}

function forecast(prediction, explain) {
  const { status, samples, validation, earlier } = prediction;
  const [title, detail] = predictionCopy(prediction);
  const pool = '此前有 ' + earlier + ' 杯同配方记录，有效评分 ' + samples + ' 杯。';
  let text = status === 'ready' ? '个人预测 ' + title + '，取自最相似的 5 杯。' : pool + title + '。' + detail;
  if (validation) {
    text += '验证了 ' + validation.count + ' 杯。';
    if (validation.count) text += '平均绝对误差 ' + fmt(validation.mae, ' 分', 2) + '。';
  }
  if (explain) text += '按萃取顺序标注有助于验证。每次验证只用更早萃取且更早保存的评分。';
  return { text, source: 'predict' };
}

function adjustment(advice, explain) {
  const { title, detail, pairs } = adviceCopy(advice);
  if (pairs) {
    const evidence = pairs.map(pair => pair.join('，')).join('。');
    const test = explain ? '共比较 ' + advice.candidates + ' 组候选，已校正多组比较带来的误报风险。' : '';
    return { text: title + '。' + evidence + '。' + detail + test, source: 'compare', id: advice.reference.source_shot_id };
  }
  let text = title + '。' + detail;
  if (explain && advice.status === 'yield') {
    const limit = advice.yield_tolerance;
    text = weightGap(advice.current) + '偏差超过 ' + fmt(limit, ' g', 2) + ' 的检查线（目标的 5% 与 1 g 取较大值）。先确认称重，再判断研磨。';
  }
  return { text, source: 'adjust' };
}

function describe(view, topic, explain, input) {
  const { advice, prediction, metrics, baseline } = view;
  switch (topic) {
    case 'summary': {
      const { title } = adviceCopy(advice);
      let text = '本杯用时 ' + fmt(metrics.duration_seconds, ' s', 2) + '。' + weightGap(advice.current);
      if (baseline.shots.length) text += history(view, false, '时长').text;
      if (metrics.consistency != null) text += '执行一致性 ' + percent(metrics.consistency) + '。';
      if (metrics.rating != null) text += '你给这杯打了 ' + fmt(metrics.rating, ' 分', 2) + '。';
      else if (prediction.status === 'ready') text += '个人预测 ' + fmt(prediction.score, ' 分') + '。';
      else text += '口味还需要你品尝确认。';
      return { text: text + title + '。', source: 'adjust' };
    }
    case 'weight': return { text: measures(view), source: 'adjust' };
    case 'setup': {
      const dial = advice.current.grind;
      const text = dial ? '本杯的研磨刻度为 ' + dial + '。' : '本杯未记录研磨刻度。可以在「咖啡豆与研磨」中补录。';
      return { text, source: 'adjust' };
    }
    case 'curve': {
      const { pressure, flow, group_temperature: temperature } = view.features.series;
      const data = [['萃取时长', metrics.duration_seconds, 's'], ['平均压力', pressure.mean, 'bar'],
        ['平均流量', flow.mean, 'mL/s'], ['冲煮头平均温度', temperature.mean, '°C'],
        ['压力平均绝对偏差', metrics.pressure_mae, 'bar'], ['流量平均绝对偏差', metrics.flow_mae, 'mL/s']];
      const values = data.filter(([, number]) => number != null).map(([label, number, unit]) => label + ' ' + fmt(number, ' ' + unit, 2));
      if (metrics.consistency != null) values.push('执行一致性 ' + percent(metrics.consistency));
      return { text: values.join('，') + '。偏差按机器报告的目标值计算。', source: 'detail' };
    }
    case 'baseline': return history(view, false, input, explain);
    case 'previous': return history(view, true, input, explain);
    case 'favorite': return favorite(baseline);
    case 'adjust': return adjustment(advice, explain);
    case 'predict': return forecast(prediction, explain);
    case 'record': return { text: '在「本地标注」选择「纳入分析」，按实际口味打 0–10 分。补充豆子批次、磨豆机和刻度后保存，方便比较同条件记录。', source: 'editor' };
    case 'taste': {
      const marks = ['acidity', 'bitterness', 'sweetness'].map((key, i) => {
        const score = view.review?.[key];
        return score ? ['酸度', '苦感', '甜感'][i] + ' ' + score + '/5' : '';
      }).filter(Boolean);
      const tasting = marks.length ? '本杯已记录' + marks.join('、') + '。' : '请按品尝结果记录酸度、苦感和甜感，曲线无法直接判断风味。';
      return { text: tasting + adviceCopy(advice).title + '。', source: 'editor' };
    }
    default: return { text: '可以问我这杯的液重、曲线、同配方历史、个人评分或下一杯怎么调。', source: 'detail' };
  }
}

export function answer(view, question, previous) {
  const blocked = unavailable[view.advice.status];
  if (blocked) return { topic: 'blocked', text: blocked.join('。'), source: 'detail' };
  const input = question.normalize('NFKC').replace(/[^\p{Letter}\p{Number}]/gu, '');
  const explain = /^(为什么呢?|怎么判断的?|依据是什么|根据什么|能解释一下吗|具体差多少|差多少)$/.test(input);
  let topic = explain ? previous : classify(input);
  if (/上次|上一杯|上杯|上一次/.test(input)) topic = 'previous';
  else if (/平时|基线/.test(input)) topic = 'baseline';
  else if (previous === 'previous' && /^那?(评分|打分|分数|几分|研磨刻度|刻度)呢?$/.test(input)) topic = previous;
  else if (['previous', 'baseline'].includes(previous) && /^那?(压力|流量|时长|时间|液重|重量)呢?$/.test(input)) topic = previous;
  else if (/研磨度|刻度/.test(input) && !/调|改|建议|合适|粗|细|下次|下一杯/.test(input)) topic = 'setup';
  else if (/过慢|太慢|这么慢|过快|太快|堵塞|通道效应/.test(input)) topic = 'adjust';
  else if (/偏酸|偏苦|太酸|太苦|[酸苦甜]吗/.test(input)) topic = 'taste';
  if (explain && previous === 'summary') topic = 'adjust';
  if (!topic || /启动|开机|关机|删除|写入|替我保存|帮我保存|存下来|自动调节/.test(input)) topic = 'help';
  return { topic, ...describe(view, topic, explain, input) };
}
