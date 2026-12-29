"""Build typed, reviewable effects and derive a write allowlist from user decisions."""
from copy import deepcopy
from hashlib import sha256
import json
from io import BytesIO
from collections import Counter

from docx import Document

from .agent import Style
from .perception import scan
from .special import caption_position, object_values, TEX
from .writer import duplicate_prefixes

MODES = ('hybrid', 'preapprove', 'auto', 'inspect')
OBJECTS = {'table': '表格', 'image': '图片', 'code': '代码段', 'formula': '独立公式'}


def validate(mode, decisions, edits):
    if mode not in MODES:
        raise ValueError('无法识别的审查模式')
    if not isinstance(decisions, dict) or any(v not in ('approve', 'reject') for v in decisions.values()):
        raise ValueError('审批只支持批准或拒绝')
    if not isinstance(edits, dict) or any(not isinstance(values, dict) for values in edits.values()):
        raise ValueError('请按段落和属性填写修改要求')
    return {key: Style.model_validate(values, strict=True).model_dump(exclude_none=True)
            for key, values in edits.items()}


def _value(source, field, kind):
    if field == 'role':
        return source['level']
    if field == 'position':
        return caption_position(source['paragraph'], kind)
    if field not in ('font', 'size', 'bold'):
        return source.get(field)
    values = []
    for run in source['runs']:
        if (run['protected'] or not run['text'].strip() or TEX.fullmatch(run['text'].strip())
                or run['run']._r.getparent() is not source['paragraph']._p):
            continue
        values.extend(run['fonts'] if field == 'font' else [run[field]])
    distinct = list(dict.fromkeys(values))
    if not distinct:
        return None
    return distinct[0] if len(distinct) == 1 else distinct


def _operation(target, field, before, after, *, text, source, evidence, risk, signature, depends=(), scope=''):
    # A changed role or rule invalidates its old approval even on the same paragraph.
    identity = json.dumps([signature, target, field, after, scope, depends], sort_keys=True, ensure_ascii=False)
    return dict(id='op-' + sha256(identity.encode()).hexdigest()[:20], target=target, field=field,
                text=text, before=before, after=after, actual=before, source=source,
                evidence=evidence, risk=risk, depends_on=list(depends), verified=False)


def _origin(spec, row, field):
    key = str(row['role']) if row['role'] > 0 or row['kind'] == 'body' else row['kind']
    source = spec['sources'].get(key, {}).get(field)
    if not source and row['kind']=='list':
        source = spec['sources'].get('0', {}).get(field)
    return source or '文档结构'


def _structure(row, observation):
    terms = [row['reason'], '原样式 ' + (getattr(observation['paragraph'].style,'name',None) or '未指定'),
             f"字号 {observation['size']:g} 磅，加粗覆盖 {observation['bold']:.0%}"]
    if row['structure']['automatic']:
        terms.append('Word 自动列表，保留编号与层级')
    if row['structure']['partial_bold']:
        terms.append('含局部强调')
    if row.get('outline_parent'):
        terms.append('上级标题 ' + row['outline_parent'])
    if row.get('model_role') is not None:
        terms.append('模型候选 ' + ('正文' if row['model_role']==0 else f"H{row['model_role']}"))
    if row['reason'] == '局部窗口语义判定':
        terms.append('模型参与判断，需核对前后文')
    return '。'.join(terms)


def _paragraph_ops(state, sources, duplicates):
    spec = state['spec']
    parents = {}
    headings = {}
    role_ops = {}
    number_ops = []
    for row in state['rows']:
        key, level, kind = row['id'], row['role'], row['kind']
        plan = state['plan'][key]
        if plan['skip'] or kind in ('formula', 'code'):
            continue
        src = sources[key]
        explicit = state['edits'].get(key, {})
        if level > 0:
            headings = {n: item for n, item in headings.items() if n < level}
            if level-1 in headings:
                row['outline_parent'] = headings[level-1]
            headings[level] = key + ' ' + row['text'][:40]
        evidence = _structure(row, src)
        identity = dict(text=row['text'], scope=[level, kind], signature=state['signature'])
        dependencies = []
        if level > 0:
            parents = {n: op for n, op in parents.items() if n < level}
            dependencies = list(parents.values())
        if '大纲级别' in row['issues']:
            risk = 'high' if row['reason'] == '局部窗口语义判定' else 'medium'
            if row['heading_style'] and src['level'] == level:
                risk = 'low'  # Only make the existing heading's outline level explicit.
            op = _operation(key, 'role', src['level'], level, **identity,
                            source=row['reason'], evidence=evidence + '。同步段落样式与大纲级别',
                            risk=risk, depends=dependencies)
            op['before_style'] = getattr(src['paragraph'].style,'name',None)
            op['after_style'] = f'Heading {level}' if level else 'Normal'
            yield op
            if src['level'] != level:
                role_ops[key] = op['id']
                dependencies = [op['id']]
                if level > 0:
                    parents[level] = op['id']
        for field, value in plan['rule'].items():
            before = _value(src, field, kind)
            if field not in row['issues'] and before == value:
                continue
            if field in ('font','size','bold') and before is None:
                continue
            origin = '人工指定' if field in explicit else _origin(spec, row, field)
            risk = 'high' if field == 'position' else 'low'
            if field == 'bold' and row['structure']['partial_bold']:
                risk = 'medium'
            if '模型' in origin or row['reason'] == '局部窗口语义判定':
                risk = 'medium' if risk == 'low' else risk
            yield _operation(key,field,before,value,**identity,source=origin,
                             evidence=evidence, risk=risk,depends=dependencies)
        if plan['prefix']:
            number_ops.append((row, dependencies, identity))
        if key in duplicates:
            yield _operation(key,'dedupe',duplicates[key],'',**identity,source='自动编号定义',
                             evidence='手输前缀与编号实例、层级及序号一致，删除会改变文字',
                             risk='high',depends=dependencies)
    # Neighbouring headings can occur later in the document. Resolve their
    # operation IDs before deciding whether a missing number may be inserted.
    for row, dependencies, identity in number_ops:
        key = row['id']
        witnesses = row.get('number_evidence', [])
        note = next((x for x in row['issues'] if '编号' in x),'检查相邻标题')
        if witnesses:
            note += '。同级依据 ' + '、'.join(k + ' ' + sources[k]['text'][:32] for k in witnesses)
        required = list(dependencies) + [role_ops[k] for k in witnesses if k in role_ops]
        yield _operation(key, 'numbering', '', state['plan'][key]['prefix'], **identity,
                         source='人工指定' if key in state['numbers'] else _origin(spec,row,'numbering'),
                         evidence=note, risk='medium', depends=required)


def _object_ops(spec, doc, signature):
    if not any(spec['rules'].get(key) for key in OBJECTS):
        return
    values = object_values(doc)
    for kind, label in OBJECTS.items():
        count = values[kind]['count']
        if not count:
            continue
        for field, target in spec['rules'].get(kind, {}).items():
            before = values[kind].get(field, [])
            if not before or all(v == target for v in before):
                continue
            if field == 'max_width_cm' and all(v is not None and v <= target for v in before):
                continue
            risk = 'high' if field in ('number_align','position') else 'medium'
            yield _operation('@'+kind, field, before, target, text=f'{label}（共 {count} 项）',
                             signature=signature,
                             source=spec['sources'][kind][field], risk=risk,
                             evidence='按文档顺序记录对象属性，复杂结构由写回工具再次判定')


def _status(op, mode, decisions, approved):
    if mode == 'inspect':
        return 'proposed'
    choice = decisions.get(op['id'])
    if choice == 'reject':
        return 'rejected'
    if any(key not in approved for key in op['depends_on']):
        return 'blocked'
    if choice == 'approve':
        return 'applied'
    if mode == 'preapprove':
        return 'pending'
    if op['source'] in ('人工指定','人工复核'):
        return 'applied'
    if op['risk'] == 'low' or (mode == 'auto' and op['risk'] == 'medium'):
        return 'applied'
    return 'pending'


def authorize(state, original):
    doc = Document(BytesIO(original))
    sources = {r['id']: r for r in scan(doc)}
    removals = duplicate_prefixes(doc, state['roles'])
    ops = list(_paragraph_ops(state, sources, removals))
    ops.extend(_object_ops(state['spec'], doc, state['signature']))
    known = {op['id'] for op in ops}
    stale = state['decisions'].keys() - known
    if stale - {op['id'] for op in state.get('operations', [])}:
        raise ValueError('审批包含未知操作，请重新打开对应版本')
    choices = {k:v for k,v in state['decisions'].items() if k in known}
    plan = deepcopy(state['plan'])
    rules = {key: rule for key,rule in state['spec']['rules'].items() if key not in OBJECTS}
    for item in plan.values():
        item.update(skip=True, bind=False, dedupe=False, preserve=[], prefix='', rule={})
    approved = set()
    for op in ops:
        key, field = op['target'], op['field']
        op['decision'] = choices.get(op['id'], 'auto')
        op['status'] = _status(op, state['mode'], choices, approved)
        if op['status'] != 'applied':
            if not key.startswith('@') and field in Style.model_fields:
                plan[key]['preserve'].append(field)
            continue
        approved.add(op['id'])
        if key.startswith('@'):
            rules.setdefault(key[1:], {})[field] = op['after']
            continue
        item = plan[key]
        item['skip'] = False
        if field == 'role':
            item['bind'] = True
        elif field == 'dedupe':
            item['dedupe'] = True
        elif field == 'numbering':
            item['prefix'] = op['after']
        else:
            item['rule'][field] = op['after']
    for key, item in plan.items():
        if item['kind'] in ('code','formula') and not state['plan'][key]['skip']:
            item['rule'] = dict(rules.get(item['kind'],{}))
            item['skip'] = not item['rule']
    reusable = [key for key in state.get('fragments', {}) if state.get('authorized', {}).get(key) == plan.get(key)]
    return dict(operations=ops, decisions=choices, authorized=plan, approved_rules=rules,
                reusable=reusable, invalidated=sorted(stale))


def readback(state, output):
    """Record verified values from the deliverable, including retained properties."""
    doc = Document(BytesIO(output))
    rows = {r['id']:r for r in scan(doc)}
    objects = None
    operations = deepcopy(state['operations'])
    for op in operations:
        target, field = op['target'], op['field']
        if target.startswith('@'):
            if objects is None:
                objects = object_values(doc)
            op['actual'] = objects[target[1:]].get(field, [])
        elif field in ('numbering', 'dedupe'):
            prefix = op['after'] or op['before']
            op['actual'] = prefix if rows[target]['text'].startswith(prefix) else ''
        else:
            op['actual'] = _value(rows[target], field, state['plan'][target]['kind'])
            if field == 'role':
                op['actual_style'] = getattr(rows[target]['paragraph'].style, 'name', None)
        if op['status'] == 'applied':
            if target.startswith('@'):
                def matches(value):
                    if field == 'max_width_cm':
                        return value is not None and value <= op['after'] + 1e-5
                    return value == op['after']
                if not op['actual'] or not all(matches(value) for value in op['actual']):
                    op['status'] = 'blocked'
                else:
                    op['verified'] = True
            elif field in ('numbering','dedupe','position') and op['actual'] != op['after']:
                op['status'] = 'blocked'
            elif op['actual'] == op['before'] and field != 'role':
                op['status'] = 'unchanged'
            else:
                op['verified'] = True
    return operations, {key: row['level'] for key, row in rows.items()}


def counts(operations):
    return dict(Counter(op['status'] for op in operations))
