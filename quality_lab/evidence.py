from __future__ import annotations

import json
import re

from . import advice, diagnostics, experiments, insights, llm, overview, similar
from .features import EXTRACTOR_VERSION

METRICS = {
    'duration': ('总时长', 's'), 'preinfusion': ('预浸泡', 's'), 'pouring': ('萃取段', 's'),
    'pressurization': ('建压至 2 bar', 's'), 'pressure': ('平均压力', 'bar'), 'flow': ('平均流量', 'mL/s'),
    'temperature': ('冲煮头温度', '°C'), 'temperature_mae': ('温度绝对偏差', '°C'),
    'resistance': ('粉饼阻力', 'bar·s/mL'), 'yield_delta': ('源端液重与目标差', 'g'),
    'rating': ('已确认评分', '分'), 'yield_g': ('液重', 'g'), 'dose_g': ('粉量', 'g'), 'grind': ('研磨刻度', ''),
    'target_yield': ('目标液重', 'g'),
}
STATUS = {
    'collecting': '积累样本中', 'attention': '需关注', 'hint': '单项提示', 'typical': '未见明显偏离',
    'ready': '可用', 'uniform': '历史评分相同', 'validating': '等待更多验证样本', 'weak': '预测改善不稳定',
    'distant': '相似萃取不足', 'incomplete': '本杯数据不足', 'unknown_time': '萃取时间未知',
    'preparation': '先检查布粉和压粉', 'yield': '先核对目标液重', 'conflict': '出液速度标注冲突',
    'finer': '研磨调细一小步', 'coarser': '研磨调粗一小步', 'missing': '需补齐本杯参数',
    'separated': '两组萃取时间没有重叠', 'hold': '先沿用本杯参数', 'trial': '有可试验的单项调整',
    'rising': '持续上升', 'falling': '持续下降', 'steady': '未见持续变化', 'observation': '仅供观察',
    'waiting': '等待配对', 'paired': '待品饮反馈', 'complete': '已完成', 'better': '明显改善',
    'slightly': '略有改善', 'same': '没有变化', 'worse': '更差了',
}
EVENTS = {
    **{key: label for key, (label, _) in METRICS.items()},
    'temperature_sd': '冲煮头温度波动', 'pressure_mae': '压力偏差', 'flow_mae': '流量偏差',
    'scale_negative': '负重量', 'scale_gap': '称重中断', 'scale_jump': '秤读数跳变',
    'low_flow': '持续高压低流量', 'resistance_drop': '压力下降且流量增加',
}
TOOLS = {
    'compare_previous': '对比同一调参会话紧邻的上一杯',
    'get_baseline': '查询统计页当前窗口内同名配方的历史基线',
    'get_drift': '查看同配方时长、流量、阻力等趋势与漂移判定',
    'get_bean_history': '按时间从近到远查询本杯之前同豆批次的有效记录',
    'get_golden_shot': '查找同批次同配方的黄金萃取',
    'find_similar_shots': '按曲线查找同配方最相似的萃取',
    'get_preferences': '本杯满意度、复刻意愿和与上杯的偏好，近三十天其他高分记录及最近未打分的品饮反馈',
    'get_experiments': '查看以本杯为基准或对照的调参实验及结果',
}
SATISFACTION = {'unhappy': '不满意', 'fair': '一般', 'happy': '满意', 'excellent': '非常满意'}
PREFERENCE = {'previous': '上一杯更好', 'same': '差不多', 'current': '这一杯更好', 'unsure': '无法判断'}


def fact(label, value, unit='', source='report', **target):
    if isinstance(value, float):
        value = f'{value:.3f}'.rstrip('0').rstrip('.')
    return dict(label=label, value=f'{value} {unit}'.strip(), source=source, **target)


def public(facts):
    return {key: f"{item['label']} · {item['value']}" for key, item in facts.items()}


def measurement(key, value, prefix='', **target):
    label, unit = METRICS[key]
    return fact(prefix + label, value, unit, **target)


def _recorded_grind(dial):
    setting = dial['setting']
    if not dial['inferred_grind'] and re.fullmatch(r'[0-9]{1,5}(?:\.[0-9]{1,4})?', setting or ''):
        return setting


def shot_facts(view):
    report = view['report']
    if report['status'] == 'ineligible':
        raise llm.Error(409, 'ai_ineligible', '仅分析数据完整且有效的意式萃取。')
    checkup = view['checkup']
    diagnostic = view['diagnostics']
    prediction = view['prediction']
    session = view['session']
    facts = {
        'history': fact('同配方同目标历史样本', diagnostic['samples'], '杯'),
        'diagnosis': fact('异常检测状态', STATUS.get(diagnostic['status'], '暂不分析'), source='detail'),
        'frames': fact('采样帧数', checkup['data']['frames']),
        'advice': fact('本地调参建议', STATUS.get(view['advice']['status'], '暂不分析'), source='adjust'),
        'prediction': fact('个人预测状态', STATUS.get(prediction['status'], '暂不分析'), source='predict'),
        'ratings': fact('预测可用历史评分', prediction['samples'], '杯', 'predict'),
        'minimum': fact('预测最低评分样本量', prediction['minimum'], '杯', 'predict'),
    }
    if prediction['status'] == 'ready':
        facts['score'] = fact('个人预测分', prediction['score'], '分', 'predict')
    if session.get('position'):
        facts['position'] = fact('会话中的顺序', session['position'], '杯', 'sessions')
    if view['bean']['age'] is not None:
        facts['age'] = fact('烘焙后天数', view['bean']['age'], '天', 'beans')
    for key in ('dose_g', 'yield_g', 'rating'):
        if report.get(key) is not None:
            prefix = {'target': '目标', 'annotation': '标注', 'manual': '手动'}.get(report.get('dose_source'), '')
            facts[key] = measurement(key, report[key], prefix if key == 'dose_g' else '')
    target = view['features']['targets']['target_yield']
    if target['valid']:
        facts['target_yield'] = measurement('target_yield', target['value'])
    ratio = insights._ratio(report.get('yield_g'), report.get('dose_g'))
    if ratio is not None:
        label = '按目标粉量估算的粉液比' if report['dose_source'] == 'target' else '粉液比'
        facts['ratio'] = fact(label, f'1:{ratio:.3f}'.rstrip('0').rstrip('.'))
    points = report.get('trend', {}).get('points', [])
    if points and points[-1]['current_revision_id'] == view['current_revision_id']:
        if grind := _recorded_grind(points[-1]):
            facts['grind'] = measurement('grind', grind, section='trend')
    for key, metric in report['metrics'].items():
        if metric.get('value') is None:
            continue
        facts[key] = measurement(key, metric['value'])
        if metric.get('samples', 0) >= diagnostics.MINIMUM:
            facts[key + '_median'] = measurement(key, metric['median'], '历史中位数 · ')
            facts[key + '_delta'] = measurement(key, metric['delta'], '与历史中位数差值 · ')
    for key in ('pressure', 'flow'):
        if checkup[key].get('mae') is not None:
            facts[key + '_mae'] = fact(METRICS[key][0] + '跟踪绝对偏差', checkup[key]['mae'], METRICS[key][1])
    for index, event in enumerate(diagnostic['events'][:6]):
        interval = {'start': event['start'], 'end': event['end']}
        facts[f'event_{index}'] = fact('异常区间 · ' + EVENTS[event['kind']], f"{event['start']}–{event['end']}",
                                       's', 'detail', interval=interval)
    return facts


def _reference(row):
    expected = {key: row[key] for key in ('source_shot_id', 'current_revision_id', 'version')}
    return dict(source='compare', id=row['source_shot_id'], expected=expected)


def _feedback(review, prefix, title, **target):
    facts = {}
    if review.get('satisfaction') in SATISFACTION:
        facts[prefix + 'satisfaction'] = fact(title + '满意度', SATISFACTION[review['satisfaction']], **target)
    if 'repeat' in review:
        facts[prefix + 'repeat'] = fact(title + '愿意复刻', '是' if review['repeat'] else '否', **target)
    return facts


def _history_rows(db, view, name):
    query = overview.MEASUREMENTS + ' AND s.eligible AND s.source_shot_id!=?'
    args = (EXTRACTOR_VERSION, view['source_instance'], view['source_shot_id'])
    if name == 'compare_previous':
        previous = view['session']['previous']
        if previous:
            row = db.execute(query + ' AND s.current_revision_id=?', (*args, previous['current_revision_id'])).fetchone()
            if row:
                yield 'previous', '会话上一杯', row
    elif name == 'get_bean_history':
        query += ' AND s.lot=? AND s.shot_timestamp_utc<? ORDER BY s.shot_timestamp_utc DESC, s.source_shot_id LIMIT 6'
        rows = db.execute(query, (*args, view['bean']['batch'], view['shot_timestamp_utc']))
        for index, row in enumerate(rows, 1):
            yield f'bean_{index}', f'同批次倒数第 {index} 杯', row
    else:
        query += " AND s.state='accepted' AND julianday('now')-julianday(s.shot_timestamp_utc) BETWEEN 0 AND 30"
        rated = query + ' AND s.rating IS NOT NULL ORDER BY s.rating DESC, s.shot_timestamp_utc DESC, s.source_shot_id LIMIT 3'
        for index, row in enumerate(db.execute(rated, args), 1):
            yield f'top_{index}', f'近三十天其他杯评分第 {index} 名', row
        recent = query + """ AND s.rating IS NULL AND (json_extract(s.review_json, '$.satisfaction') IS NOT NULL
                         OR json_extract(s.review_json, '$.repeat') IS NOT NULL)
                         ORDER BY s.shot_timestamp_utc DESC, s.source_shot_id LIMIT 3"""
        for index, row in enumerate(db.execute(recent, args), 1):
            yield f'recent_{index}', f'近三十天未打分品饮倒数第 {index} 杯', row


def _history(db, view, name):
    facts = {}
    if name == 'get_preferences' and view['state'] == 'accepted':
        review = view['review']
        facts.update(_feedback(review, '', '本杯', source='editor'))
        if not view['session']['preference_stale'] and review.get('preference') in PREFERENCE:
            facts['preference'] = fact('本杯与会话上一杯的品饮偏好', PREFERENCE[review['preference']], source='editor')
    for prefix, label, row in _history_rows(db, view, name):
        item = overview.measurement(row)
        item['grind'] = _recorded_grind(advice.dial_details(row))
        item['duration'] = item['duration_seconds']
        if name == 'get_preferences':
            facts.update(_feedback(json.loads(row['review_json']), prefix + '_', label + ' · ', **_reference(row)))
        for field in ('duration', 'pressure', 'flow', 'resistance', 'dose_g', 'yield_g', 'rating', 'grind'):
            if item.get(field) is not None:
                title = label + ' · '
                if field == 'dose_g' and item['dose_source'] == 'target':
                    title += '目标'
                facts[f'{prefix}_{field}'] = measurement(field, item[field], title, **_reference(row))
    return facts


def query(db, view, name):
    if name not in TOOLS:
        raise llm.malformed()
    source, key = view['source_instance'], view['source_shot_id']
    facts = {}
    if name in ('compare_previous', 'get_bean_history', 'get_preferences'):
        facts = _history(db, view, name)
    elif name == 'get_drift':
        trend = view['report'].get('trend')
        if trend:
            scope = '同参数' if trend['scope'] == 'setup' else '同配方'
            for field, row in trend['metrics'].items():
                facts['drift_' + field] = fact(METRICS[field][0] + '趋势 · ' + scope, STATUS[row['status']], section='trend')
                if row['status'] in ('rising', 'falling', 'steady'):
                    for end in ('start', 'end'):
                        facts[f'{field}_{end}'] = measurement(field, row[end], '起始 · ' if end == 'start' else '近期 · ',
                                                              section='trend')
    elif name == 'get_baseline':
        baseline = view['baseline']
        facts['baseline_count'] = fact('同名配方基线样本', len(baseline['shots']), '杯', 'stats')
        for field, key_name in [('duration', 'duration_seconds'), ('yield_g', 'actual_yield'), ('rating', 'rating')]:
            median = baseline['metrics'][key_name].get('median')
            if median is not None:
                facts['baseline_' + field] = measurement(field, median, '基线中位数 · ', source='stats')
    elif name in ('get_golden_shot', 'find_similar_shots'):
        if name == 'get_golden_shot':
            items = [view['golden_match']] if view['golden_match'] else []
            prefix, label = 'golden', '同批次黄金杯'
        else:
            items = similar.search(db, source, key, 'recipe', similar.GridCache())['items'][:3]
            prefix, label = 'similar', '同配方相似杯'
        for index, item in enumerate(items, 1):
            title = f'{label} {index} · '
            facts[f'{prefix}_{index}'] = fact(title + '曲线相似度', item['similarity'], '%', **_reference(item))
            if item['rating'] is not None:
                facts[f'{prefix}_{index}_rating'] = measurement('rating', item['rating'], title, **_reference(item))
    elif name == 'get_experiments':
        for trial in experiments.history(db, source)['items']:
            if trial['changed'] or trial['deleted'] or trial['status'] == 'cancelled':
                continue
            if any(trial.get(role, {}).get('source_shot_id') == key for role in ('before', 'after')):
                parameter = {'grind': '研磨刻度', 'temperature': '首段温度', 'dose': '粉量'}[trial['parameter']]
                facts['trial'] = fact('最近关联实验 · ' + parameter, STATUS[trial.get('result') or trial['status']], source='trials')
                break
    return facts
