"""Probe raw model decisions separately from the deterministic safeguards."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from time import perf_counter

from .agent import Adviser, DEFAULT_INSTRUCTION, configure_provider, parse_local
from .benchmark import samples
from .workflow import review


RULES = [
    (DEFAULT_INSTRUCTION, parse_local(DEFAULT_INSTRUCTION)),
    ('把正文设成宋体十二磅，一级标题用黑体、十六磅，居中。',
     {'0': {'font': '宋体', 'size': 12}, '1': {'font': '黑体', 'size': 16, 'align': 'center'}}),
    ('二级标题用14磅黑体，段前6磅，段后3磅',
     {'2': {'font': '黑体', 'size': 14, 'before': 6, 'after': 3}}),
    ('正文小四宋体，首行缩进2字符，行距1.5倍',
     {'0': {'font': '宋体', 'size': 12, 'indent': 24, 'line': 1.5}}),
]
CASES = [
    ('第一章 研究背景', '目录结束', '本章阐述设计依据。', 1),
    ('故障恢复', '2 系统实现', '本节介绍系统在掉电后的恢复策略。', 2),
    ('2.1.1 性能指标', '2.1 性能测试', '我们记录请求的响应时间。', 3),
    ('2. 选择本地文件', '1. 单击导入按钮', '3. 提交文件', 0),
    ('注意：必须保存数据。', '按以下步骤操作。', '保存后可以继续。', 0),
    ('图 3-2 运行状态', '系统界面见图。', '界面包含三个区域。', -1),
    ('实验结果与预期相符。', '3.2 数据分析', '但是测试次数有限。', 0),
    ('该方法具有较好的鲁棒性。', '系统在干扰下仍然工作。', '下节介绍具体参数。', 0),
]


def probe(destination):
    if destination.exists():
        raise FileExistsError('结果已存在，请使用新的输出文件名')
    adviser = Adviser()
    started = perf_counter()
    record = dict(semantics='v2', provider=adviser.provider, model=adviser.model, method=os.getenv('COURSE_METHOD', 'function_calling'),
                  timestamp=datetime.now(timezone.utc).isoformat(), rules=[], roles=[])
    try:
        for text, expected in RULES:
            applied = adviser.rules(text)
            record['rules'].append(dict(text=text, target=expected, raw=adviser.proposed_rules,
                                        applied=applied, raw_exact=adviser.proposed_rules == expected,
                                        applied_exact=applied == expected))
        windows = [dict(id=str(i), text=text, prev=[prev], following=[after])
                   for i, (text, prev, after, _) in enumerate(CASES)]
        answers = adviser.classify(windows)
        for window, (_, _, _, label) in zip(windows, CASES):
            prediction = answers[window['id']]
            record['roles'].append(dict(**window, target=label, prediction=prediction, correct=label == prediction))
    except ValueError as exc:
        record['error'] = 'HTTP 402' if 'HTTP 402' in str(exc) else '模型请求或结构校验失败'
    record.update(tokens=adviser.tokens, calls=adviser.calls)
    if 'error' not in record:
        data, _ = list(samples(12, 2))[1]
        audit, output = review(data, use_model=True)
        record['workflow'] = {key: audit[key] for key in (
            'ok', 'model', 'calls', 'tokens', 'gates', 'input_sha256', 'errors', 'attempts')}
        if not output or audit['calls'] < 2 or not all(audit['gates'].values()):
            record['error'] = '线上端到端流程未通过'
        else:
            record['workflow']['output_sha256'] = audit['output_sha256']
        record['calls'] += audit['calls']
        record['tokens'] = (adviser.tokens + audit['tokens']
                            if adviser.tokens is not None and audit['tokens'] is not None else None)
    record['elapsed_ms'] = round((perf_counter()-started)*1000, 2)
    destination.parent.mkdir(exist_ok=True, parents=True)
    with destination.open('x', encoding='utf-8') as stream:
        json.dump(record, stream, indent=2, ensure_ascii=False)
    print(record.get('error', '完成'), '原始规范完全匹配', sum(r['raw_exact'] for r in record['rules']),
          '/', len(record['rules']), '实际采用完全匹配', sum(r['applied_exact'] for r in record['rules']),
          '角色正确', sum(r['correct'] for r in record['roles']), '/', len(record['roles']),
          'tokens', record['tokens'])
    return 'error' not in record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    args = configure_provider(parser)
    try:
        raise SystemExit(0 if probe(args.destination) else 1)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
