"""Generate anchored DOCX mutants and evaluate course report workflows."""

import argparse
import json
import re
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from random import Random
from statistics import mean
from time import perf_counter

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.shared import Pt

from .perception import PARA_ID, features, scan
from .writer import verify

VARIANTS = ('llm', 'shallow', 'local', 'style', 'full')


def _save(doc):
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def inject(data: bytes, seed=42, *, skip=()):
    """Strip heading structure, corrupt direct formatting, retain original role labels."""
    rng = Random(seed)
    doc = Document(BytesIO(data))
    rows = scan(doc)
    if not any(row['level'] for row in rows):
        raise ValueError('源文档需要至少一个一至三级标题')
    labels = {}
    for row in rows:
        level = row['level']
        key = row['id']
        labels[key] = level
        if not level:
            if row['numbered'] or key in skip:
                labels[key] = -1
            continue
        p = row['paragraph']
        p.style = 'Normal'
        props = p._p.get_or_add_pPr()
        if props.outlineLvl is not None:
            props.remove(props.outlineLvl)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER if level == 1 and rng.random() < .7 else WD_ALIGN_PARAGRAPH.LEFT
        size = rng.choice({1: [14, 16, 18, 20], 2: [12, 14, 16], 3: [11, 12, 14]}[level])
        bold = rng.random() < .8
        # Include both inherited and direct formatting conflicts in the mutants.
        inherited = rng.random() < .35
        if inherited:
            style = doc.styles.add_style('Mutant ' + key, WD_STYLE_TYPE.PARAGRAPH)
            style.base_style = doc.styles['Normal']
            style.font.size = Pt(size)
            style.font.bold = bold
            p.style = style
        for item in row['runs']:
            if not item['protected']:
                run = item['run']
                run.bold = None if inherited else bold
                run.font.size = None if inherited else Pt(size)
                run.font.name = rng.choice(['Arial', 'Times New Roman'])
    return _save(doc), labels


def _standard(rng, index):
    doc = Document()
    doc.styles['Normal'].font.size = Pt(rng.choice([10.5, 11, 12]))
    doc.styles['Normal'].paragraph_format.line_spacing = rng.choice([1.15, 1.5])
    topic = rng.choice(['图书借阅', '机房预约', '课程选课', '实验设备管理', '校园配送'])
    doc.sections[0].header.add_paragraph(topic + '系统课程设计报告')
    skip = []
    for number, title in enumerate(['需求分析', '系统设计', '功能测试'], 1):
        chinese = '一二三'[number - 1]
        prefix = [f'第{chinese}章 ', f'{number} ', f'{chinese}、', ''][index % 4]
        doc.add_heading(prefix + title, 1)
        doc.add_paragraph([
            f'{topic}系统需要记录操作时间和用户身份，管理员可以按日期查询历史记录。',
            '操作记录与用户表通过唯一标识关联，每次提交写入独立事务。',
            '测试环境部署在校内局域网，测试客户端同时模拟多名学生提交请求。',
        ][number - 1])
        section = ['用户角色', '数据结构', '并发场景'][number - 1]
        doc.add_heading(('' if index % 3 == 1 else f'{number}.1 ') + section, 2)
        doc.add_paragraph([
            '客户端提交请求后，服务端先检查操作权限，再将结果写入数据库。',
            '数据库按用户标识和提交时间建立联合索引，以支持用户历史查询。',
            '并发数从十逐步增加到五十，每组连续运行三次，记录平均响应时间。',
        ][number - 1])
        if number == 1:
            skip.append(doc.add_paragraph('1. 输入学号和密码'))
            skip.append(doc.add_paragraph('2. 选择需要办理的业务'))
            skip.append(doc.add_paragraph('核对提交记录', 'List Number'))
        if number == 2:
            doc.add_heading(('' if index % 3 == 2 else '2.1.1 ') + '检索复杂度', 3)
            p = doc.add_paragraph('顺序比较的最坏时间复杂度为 O(n')
            p.add_run('2').font.superscript = True
            p.add_run(')，引入索引后可减少重复访问。')
            formula = OxmlElement('m:oMath')
            term = OxmlElement('m:r')
            value = OxmlElement('m:t')
            value.text = 'T(n)=an+b'
            term.append(value)
            formula.append(term)
            p._p.append(formula)
        if number == 3:
            p = doc.add_paragraph()
            p.add_run('测试结论：').bold = True
            p.add_run('重复提交时，系统只保留首次操作生成的记录。')
            skip.append(p)
            p = doc.add_paragraph('测试端采用 ')
            p.add_run('Python').italic = True
            p.add_run(' 脚本记录每个请求的完成时间。')
            table = doc.add_table(rows=2, cols=2)
            for cell, text in zip(table._cells, ['并发数', '平均耗时', '50', '32 ms']):
                cell.text = text
    scan(doc)
    return _save(doc), {p._p.get(PARA_ID) for p in skip}


def samples(seed: int, count: int):
    rng = Random(seed)
    for index in range(count):
        data, skip = _standard(rng, index)
        yield inject(data, rng.getrandbits(32), skip=skip)


def demo() -> bytes:
    return next(samples(42, 1))[0]


@lru_cache(maxsize=1)
def train():
    from lightgbm import LGBMClassifier

    vectors, targets = [], []
    for data, labels in samples(7919, 8):
        for row in features(scan(Document(BytesIO(data)))):
            vectors.append(row['vector'])
            targets.append(int(labels[row['id']] > 0))
    model = LGBMClassifier(n_estimators=32, num_leaves=7, min_child_samples=6,
                           deterministic=True, force_col_wise=True, random_state=7919,
                           n_jobs=1, verbosity=-1)
    return model.fit(vectors, targets)


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _write_pair(path, data, labels):
    if path.suffix.lower() != '.docx':
        raise ValueError('输出文件扩展名应为 .docx')
    path.parent.mkdir(parents=True, exist_ok=True)
    label_path = path.with_suffix('.json')
    if path.exists() or label_path.exists():
        raise FileExistsError(f'样本或标签文件已存在：{path}')
    path.write_bytes(data)
    label_path.write_text(json.dumps(labels, indent=2), encoding='utf-8')


def _read_pair(path):
    data = path.read_bytes()
    labels = json.loads(path.with_suffix('.json').read_text(encoding='utf-8-sig'))
    rows = scan(Document(BytesIO(data)))
    if not rows or not isinstance(labels, dict) or set(labels) != {row['id'] for row in rows}:
        raise ValueError(f'{path} 标签必须覆盖所有有效段落 ID')
    if any(type(role) is not int or role not in range(-1, 4) for role in labels.values()):
        raise ValueError(f'{path} 角色必须是 -1 到 3 的整数')
    return data, labels


def _evaluation_pairs(source, semantics):
    from .holdout import evaluation_pairs, is_word_owner_file

    if semantics not in ('v1', 'v2'):
        raise ValueError('未知标签版本')
    frozen = Path(__file__).resolve().parent / 'holdout' / 'data'
    if source.resolve() == frozen or (source.name == 'data' and (source.parent / 'manifest.json').exists()):
        yield from evaluation_pairs(source.parent, semantics)
        return
    for path in sorted(source.glob('*.docx')):
        if is_word_owner_file(path):
            continue
        data, labels = _read_pair(path)
        if semantics == 'v2':
            # Adapt legacy development pairs only from source evidence and pre-existing labels.
            for row in scan(Document(BytesIO(data))):
                if labels[row['id']] != -1 or row['code'] or row['toc']:
                    continue
                text = row['text'].strip()
                marker = re.match(r'^(?:[（(]?\d+[）)]|\d+[.．、](?!\d)|[•●▪-]\s)', text)
                if marker or row['numbered'] or (0 < row['bold'] < 1 and row['runs'][0]['bold']):
                    labels[row['id']] = 0
        yield path.name, data, labels


def _measure(data, labels, audit, output, rules, *, semantics='v1'):
    predictions = {row['id']: row['role'] for row in audit.get('rows', [])}
    record = dict(labels=labels, predictions=predictions, ok=audit['ok'],
                  mode=audit.get('mode'), errors=audit.get('errors', []), model=audit.get('model'),
                  provider=audit.get('provider'),
                  calls=audit.get('calls'), proposed_rules=audit.get('proposed_rules'),
                  rules=audit.get('rules', {}), target_rules=rules,
                  attempts=audit.get('attempts'), tokens=audit.get('tokens'),
                  elapsed_ms=audit['elapsed_ms'], gates=audit.get('gates', {}),
                  repaired=[], false_edits=[], fingerprint=False, produced=bool(output))
    plan = None
    if semantics == 'v2':
        from .semantics import target_rule

        plan = {}
        pending = {item['id'] for item in audit.get('pending', []) if item['field'] == 'role'}
        for row in audit.get('rows', []):
            key = row['id']
            if row.get('manual_review') or row.get('kind') == 'skip':
                pending.add(key)
            if key in pending:
                predictions[key] = -2
            if 'kind' in row:
                rule = target_rule(row, rules)
                plan[key] = dict(kind=row['kind'], rule=rule, prefix=audit.get('number_additions', {}).get(key, ''),
                                 skip=key in pending or (row['role'] < 0 and not rule))
        if audit.get('variant') == 'style' or not plan:
            plan = None
        record.update(semantics=semantics, pending_ids=sorted(pending), status=audit.get('status'),
                      pending=audit.get('pending', []))
    if not output:
        return record
    checks = verify(data, output, predictions, rules, plan=plan)
    record.update(fingerprint=checks['fingerprint'], failed_ids=checks['failed_ids'],
                  expected_counts=checks['expected_counts'], actual_counts=checks['actual_counts'],
                  output_sha256=sha256(output).hexdigest(),
                  expected_hashes=checks['expected_hashes'], actual_hashes=checks['actual_hashes'])
    record.update(effects(data, output, semantics=semantics))
    return rescore(record, labels)


def effects(data, output, *, semantics='v1'):
    """Record output facts independent of any reviewer's reference labels."""
    before = {row['id']: row for row in scan(Document(BytesIO(data)))}
    after = {row['id']: row for row in scan(Document(BytesIO(output)))}
    promoted, changed, damaged = [], [], []
    for key, original in before.items():
        current = after.get(key)
        if not current or (current['level'] > 0 and current['level'] != original['level']):
            promoted.append(key)
        if not current or current['paragraph']._p.xml != original['paragraph']._p.xml:
            changed.append(key)
        if semantics == 'v2' and current:
            # Body formatting may change, but list structure and local emphasis must survive.
            if any(current[field] != original[field] for field in ('num_id', 'ilvl', 'text')):
                damaged.append(key)
            elif 0 < original['bold'] < 1:
                def coverage(row):
                    return ''.join(str(int(r['bold'])) * len(r['text']) for r in row['runs'])
                if coverage(original) != coverage(current):
                    damaged.append(key)
    result = dict(promoted=promoted, changed=changed)
    if semantics == 'v2':
        result['damaged'] = damaged
    return result


def rescore(record, labels):
    if labels.keys() != record['labels'].keys() or any(
            type(v) is not int or v not in range(-1, 4) for v in labels.values()):
        raise ValueError('标签范围或锚点与冻结记录不一致')
    result = dict(record, labels=labels, repaired=[], false_edits=[])
    if record['produced']:
        promoted, changed = set(record['promoted']), set(record['changed'])
        damaged = set(record.get('damaged', []))
        pending = set(record.get('pending_ids', []))
        for key, role in labels.items():
            if role > 0:
                if key not in pending and record['predictions'].get(key) == role and key not in record['failed_ids']:
                    result['repaired'].append(key)
            elif key in promoted or key in damaged or ((role == -1 or key in pending) and key in changed):
                result['false_edits'].append(key)
    return result


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _summary(records):
    from sklearn.metrics import f1_score

    versions = {r.get('semantics', 'v1') for r in records}
    if len(versions) != 1:
        raise ValueError('评测记录的标签版本不一致')
    actual, predicted = [], []
    for row in records:
        for key, role in row['labels'].items():
            actual.append(role)
            predicted.append(row['predictions'].get(key, -2))
    roles = sorted((set(actual) | set(predicted)) - {-2})
    headings = sum(role > 0 for role in actual)
    repaired = sum(len(row['repaired']) for row in records)
    false_edits = sum(len(row['false_edits']) for row in records)
    nonheadings_out = sum(sum(role <= 0 for role in row['labels'].values())
                          for row in records if row['produced'])
    tokens = [row['tokens'] for row in records]
    version = {}
    if versions == {'v2'}:
        version = dict(semantics='v2', pending_roles=sum(len(row['pending_ids']) for row in records))
    return dict(**version, documents=len(records), outputs=sum(row['produced'] for row in records),
                paragraphs=len(actual), headings=headings, repaired=repaired,
                false_edits=false_edits, evaluated_nonheadings=nonheadings_out,
                f1=float(f1_score(actual, predicted, labels=roles, average='macro', zero_division=0)),
                fa=_ratio(repaired, headings), hfr=_ratio(false_edits, nonheadings_out),
                preservation=mean(row['fingerprint'] for row in records),
                tokens=mean(tokens) if None not in tokens else None,
                elapsed_ms=mean(row['elapsed_ms'] for row in records))


def _chart(summary, path):
    from matplotlib.figure import Figure

    fig = Figure(figsize=(11, 6), layout='constrained')
    for ax, metric, title in zip(fig.subplots(2, 3).flat,
                                 ['f1', 'fa', 'hfr', 'preservation', 'tokens', 'elapsed_ms'],
                                 ['Macro F1', 'Heading repair', 'False edits', 'Fingerprint pass',
                                  'Tokens / report', 'Time / report (ms)']):
        for position, name in enumerate(VARIANTS):
            value = summary[name].get(metric)
            if value is None:
                ax.text(position, 0, 'N/A', ha='center', va='bottom', color='gray')
                continue
            ax.bar(position, value, color='#167561' if name == 'full' else '#5676a8')
            ax.text(position, value, f'{value:.3g}', ha='center', va='bottom')
        ax.set_xticks(range(len(VARIANTS)), VARIANTS)
        ax.set_xlim(-.6, len(VARIANTS) - .4)
        ax.set_ylim(0, max(1.15, ax.get_ylim()[1] * 1.15))
        ax.set_title(title)
        ax.spines[['top', 'right']].set_visible(False)
    fig.savefig(path, dpi=160)


def evaluate(source, destination, use_model=False, *, semantics='v2'):
    # The CLI executes this module as __main__. Warm the exact cache used by workflow.
    from .benchmark import train as workflow_train
    from .workflow import DEFAULT_INSTRUCTION, parse_local, review

    if any((destination / name).exists() for name in ('summary.json', 'metrics.png', 'evidence.jsonl')):
        raise FileExistsError('已有评测结果，请指定新的输出目录')
    pairs = list(_evaluation_pairs(source, semantics))
    if not pairs:
        raise ValueError('未找到待评测的 DOCX')
    rules = parse_local(DEFAULT_INSTRUCTION)
    workflow_train()
    destination.mkdir(parents=True, exist_ok=True)
    groups = {name: [] for name in VARIANTS}
    with (destination / 'evidence.jsonl').open('x', encoding='utf-8') as evidence:
        for name, data, labels in pairs:
            for variant in VARIANTS:
                if variant == 'llm' and not use_model:
                    continue
                start = perf_counter()
                try:
                    audit, output = review(data, DEFAULT_INSTRUCTION, use_model=use_model, variant=variant, mode='benchmark')
                except Exception as exc:
                    audit = dict(ok=False, errors=[str(exc)], elapsed_ms=(perf_counter() - start) * 1000)
                    output = None
                record = _measure(data, labels, audit, output, rules, semantics=semantics)
                record.update(file=name, variant=variant, input_sha256=sha256(data).hexdigest(), semantics=semantics)
                evidence.write(_json(record) + '\n')
                evidence.flush()
                if use_model and not output and not audit.get('rows'):
                    raise RuntimeError('模型评测中止，已保留诊断。' + ' '.join(record['errors']))
                groups[variant].append(record)
    summary = {name: _summary(records) if records else {'unavailable': 'Requires --model'}
               for name, records in groups.items()}
    (destination / 'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    _chart(summary, destination / 'metrics.png')
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    generate = commands.add_parser('generate', help='生成合成样本及标签')
    generate.add_argument('folder', type=Path)
    generate.add_argument('--seed', type=int, default=42)
    generate.add_argument('--count', type=int, default=5)
    for name in ('inject', 'labels', 'evaluate'):
        command = commands.add_parser(name)
        command.add_argument('source', type=Path)
        command.add_argument('destination', type=Path)
        if name == 'evaluate':
            command.add_argument('--model', action='store_true')
            command.add_argument('--semantics', choices=('v1', 'v2'), default='v2')
        if name == 'inject':
            command.add_argument('--seed', type=int, default=42)
    args = parser.parse_args()
    if args.command == 'generate':
        if args.count < 1 or args.seed == 7919:
            parser.error('样本数须大于零，训练种子 7919 保留')
        for index, (data, labels) in enumerate(samples(args.seed, args.count), 1):
            _write_pair(args.folder / f'course_{args.seed}_{index:03d}.docx', data, labels)
    elif args.command == 'evaluate':
        try:
            print(_json(evaluate(args.source, args.destination, args.model, semantics=args.semantics)))
        except (ValueError, OSError, RuntimeError) as exc:
            parser.error(str(exc))
    elif args.command == 'inject':
        _write_pair(args.destination, *inject(args.source.read_bytes(), args.seed))
    else:
        doc = Document(args.source)
        labels = {row['id']: row['level'] for row in scan(doc)}
        _write_pair(args.destination, _save(doc), labels)
        print('已按原大纲创建标签草稿，请逐段人工核对后再评测。')


if __name__ == '__main__':
    main()
