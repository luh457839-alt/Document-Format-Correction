"""LangGraph review workflow. All writes start from the immutable upload."""
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import re
from time import perf_counter
from typing import TypedDict
from zipfile import BadZipFile

from docx import Document
from langgraph.graph import END, START, StateGraph
from lxml.etree import XMLSyntaxError
from pydantic import ValidationError

from .agent import DEFAULT_INSTRUCTION, Adviser, parse_local
from .package import check_package
from .perception import features, prefix_level, scan
from .writer import repair, verify


class State(TypedDict, total=False):
    original: bytes
    instruction: str
    adviser: Adviser | None
    variant: str
    rules: dict
    rows: list
    roles: dict
    overrides: dict[str, int]
    output: bytes | None
    history: list
    evidence: dict
    errors: list


def _rules(state):
    adviser = state['adviser']
    text = state['instruction']
    rules = adviser.rules(text) if adviser else parse_local(text)
    return {'rules': rules}


def _summary(row, role, reason, rules):
    issues = []
    if role >= 0:
        if role != row['level']:
            issues.append('大纲级别')
        for key, value in rules.get(str(role), {}).items():
            if key in ('font', 'size', 'bold'):
                if any((set(run['fonts']) != {value} if key == 'font' else run[key] != value)
                       for run in row['runs'] if run['text'].strip() and not run['protected']):
                    issues.append(key)
            elif row[key] != value:
                issues.append(key)
    return {**{k: row[k] for k in ('id','text','level')}, 'role': role, 'reason': reason,
            'issues': issues, 'score': round(row.get('score', 0), 3)}


def _offline(row):
    text = row['text'].strip()
    style = getattr(row['paragraph'].style, 'name', '') or ''
    if row['level'] and re.match(r'^(Heading|标题)\s*[123]$', style, re.I):
        return row['level']
    if row['numbered'] or style.lower().startswith('list'):
        return -1
    if re.match(r'^[（(]?(?:\d+|[a-z])[）)]|^[-•]\s|^\[\d+\]|^[ivx]+\.\s', text):
        return -1
    if 0 < row['bold'] < 1 and re.search('[：:]', text[:14]):
        return -1
    if re.match(r'^(?:图|表)\s*\d+(?:[.-]\d+)?\s+', text):
        return -1
    if re.match(r'^\d+[、.．](?!\d)', text) and (
        text.endswith(('。','；','：')) or '：' in text[:14]
        or re.search(r'[、.．]\s*(?:输入|选择|执行|点击|单击|打开|运行|安装|设置|启动|创建|保存|提交|检查|删除)', text)
    ):
        return -1
    if len(text) > 48 or text.endswith(('。','；','！','？','：','，')):
        return 0
    if row['level']:
        return prefix_level(text) or row['level']
    if re.fullmatch(r'(?:需求分析|系统设计|功能测试|总结|参考文献|致谢|引言|绪论|摘要|结论)', text):
        return 1
    if row['score'] >= .5 or (prefix_level(text) and len(text) <= 30 and text[-1] not in '，。；：'):
        return row['suggested'] or prefix_level(text) or 2
    return 0


def _diagnose(state):
    variant, adviser = state['variant'], state['adviser']
    rows = scan(Document(BytesIO(state['original'])), shallow=variant in ('shallow', 'llm'))
    if not rows:
        raise ValueError('未找到可审查的正文段落')
    overrides = state['overrides']
    if overrides.keys() - {row['id'] for row in rows}:
        raise ValueError('复核段落与当前文档不匹配，请重新上传')
    if variant == 'llm':
        answers = adviser.classify([{'id': r['id'], 'text': r['text']} for r in rows])
        return {'rows': [_summary(r, answers[r['id']], '全文模型判定', state['rules']) for r in rows]}
    from .benchmark import train
    features(rows)
    probabilities = train().booster_.predict([r['vector'] for r in rows], num_threads=1)
    windows, output = [], []
    for i, (row, prob) in enumerate(zip(rows, probabilities)):
        if row['id'] in overrides:
            role = overrides[row['id']]
            if (row.get('toc') or row.get('code')) and role != -1:
                raise ValueError('目录和代码段仅支持保留原样')
            output.append(_summary(row, role, '人工复核', state['rules']))
            continue
        if row.get('toc') or row.get('code'):
            output.append(_summary(row, -1, '目录或代码保护', state['rules']))
            continue
        score = .55 * row['score'] + .45 * float(prob)
        row['score'] = score
        text = row['text'].strip()
        if variant == 'local':
            role = (row['suggested'] or 2) if score >= .5 else 0
            reason = '仅初筛'
        else:
            role = _offline(row)
            reason = '已有大纲' if row['level'] else '聚类与局部规则'
            ambiguous = (.35 <= score <= .85 or (len(text) <= 24 and text[-1] not in '。！？；' and score < .35)
                         or (0 < row['bold'] < 1 and '：' in text[:14]))
            if adviser and ambiguous and not row['level'] and not row['numbered'] and role != -1:
                windows.append(dict(id=row['id'], text=text[:160], score=round(score, 2),
                                    level=row['suggested'], numbered=row['numbered'],
                                    prev=[r['text'][:56] for r in rows[max(0,i-2):i]],
                                    following=[r['text'][:56] for r in rows[i+1:i+3]]))
        output.append(_summary(row, role, reason, state['rules']))
    choices = {}
    for start in range(0, len(windows), 12):
        choices.update(adviser.classify(windows[start:start+12]))
    for i, row in enumerate(rows):
        if row['id'] in choices:
            suggestion = choices[row['id']]
            # A complete sentence needs independent structural support for promotion.
            text = row['text'].strip()
            if suggestion > 0 and text.endswith(('。','；','！','？')) and row['score'] < .5:
                suggestion = 0
            output[i] = _summary(row, suggestion, '局部窗口语义判定', state['rules'])
    return {'rows': output}


def _number(text):
    if match := re.match(r'^\s*(\d+(?:[.．]\d+){0,2})(?=\s|[、.．\u4e00-\u9fff])', text):
        return [int(n) for n in re.split('[.．]', match[1])]
    if match := re.match(r'^\s*(?:第([零一二三四五六七八九十\d]+)[章节]|([一二三四五六七八九十]+)、)', text):
        token = match[1] or match[2]
        if token.isdigit():
            return [int(token)]
        digits = '零一二三四五六七八九'
        left, sep, right = token.partition('十')
        if len(left) <= 1 and len(right) <= 1 and '十' not in right:
            return [(digits.index(left or '一') * 10 + digits.index(right)) if sep else digits.index(left)]
    return []


def _infer_first_parent(rows):
    """Repair the logical counter only when two children and a sibling agree."""
    headings = [row for row in rows if row['role'] > 0]
    if len(headings) < 4 or headings[0]['role'] != 1:
        return
    first = _number(headings[1]['text'])
    if len(first) != 2 or first[1] != 1 or first[0] < 1:
        return
    chapter = first[0]
    if _number(headings[0]['text']) == [chapter]:
        return
    if _number(headings[2]['text']) != [chapter, 2]:
        return
    sibling = next((_number(r['text']) for r in headings[3:] if r['role'] == 1), [])
    if sibling == [chapter + 1]:
        headings[0]['logical_number'] = chapter
        headings[0]['manual_review'] = True
        headings[0]['issues'].append(f'依据连续子节推断章号为 {chapter}，保留原文，请核对编号')


def topology(rows):
    """Track the parent stack, resetting descendant counters on each sibling."""
    _infer_first_parent(rows)
    stack = []
    for i, row in enumerate(rows):
        level = row['role']
        if level <= 0:
            continue
        path = [row['logical_number']] if 'logical_number' in row else _number(row['text'])
        if len(path) > 1:
            level = len(path)
        level = min(level, len(stack) + 1)
        if level != row['role']:
            row['issues'].append(f'层级调整 H{row["role"]} → H{level}')
            row['role'] = level
        number = path[-1] if path else None
        if len(path) > 1 and path[:-1] != stack[:level-1]:
            row['role'] = -1
            row['issues'].append('父编号不匹配，保留原段待复核')
            continue
        if len(stack) >= level and number is not None and number != stack[level-1] + 1:
            # Backtrack a spurious preceding sibling if the next number confirms this sequence.
            previous = next(r for r in reversed(rows[:i]) if r['role'] == level)
            following = next((_number(r['text']) for r in rows[i+1:] if 0 < r['role'] <= level), [])
            if not _number(previous['text']) and number == 1:
                pass  # Start a numbered chapter sequence after unnumbered front matter.
            elif (following == path[:-1] + [number + 1] and number == stack[level-1]
                    and len(stack) == level and previous.get('score', 0) < row.get('score', 0)):
                previous['role'] = -1
                previous['issues'].append('回溯排除重复编号')
            else:
                row['role'] = -1
                row['issues'].append('同级编号不连续，保留原段待复核')
                continue
        inferred = stack[level-1] + 1 if len(stack) >= level else 1
        stack = stack[:level-1] + [number if number is not None else inferred]


def _plan(state):
    rows = state['rows']
    if state['variant'] not in ('llm', 'local'):
        topology(rows)
    roles = {row['id']: row['role'] for row in rows}
    conflicts = [key for key, role in state['overrides'].items() if roles[key] != role]
    if conflicts:
        raise ValueError('复核层级与上级标题或编号存在冲突，请检查段落 ' + '、'.join(conflicts))
    return {'rows': rows, 'roles': roles}


def _write(state):
    retry = state.get('evidence', {}).get('failed_ids', [])
    data = repair(state['original'], state['roles'], state['rules'],
                  style_only=state['variant'] == 'style', retry_ids=retry)
    return {'output': data}


def _validate(state):
    if state['variant'] == 'style':
        return {'history': [{'skipped': '仅挂样式实验'}], 'errors': [], 'evidence': {}}
    errors = []
    evidence = dict(schema=False, fingerprint=False, effective=False)
    try:
        check_package(state['output'])
        evidence['schema'] = True
        evidence.update(verify(state['original'], state['output'], state['roles'], state['rules']))
        errors.extend(evidence.pop('errors'))
        if not errors and not (evidence['fingerprint'] and evidence['effective']):
            errors.append('指纹或格式读回校验失败')
    except (BadZipFile, ValueError, XMLSyntaxError, KeyError) as exc:
        errors.append(str(exc)[:500])
    history = state['history'] + [dict(errors=errors, retry_ids=evidence.get('failed_ids', []))]
    return dict(history=history, evidence=evidence, errors=errors, output=None if errors else state['output'])


@lru_cache
def _graph():
    graph = StateGraph(State)
    nodes = [('rules', _rules), ('diagnose', _diagnose), ('outline', _plan),
             ('repair', _write), ('verify', _validate)]
    previous = START
    for name, node in nodes:
        graph.add_node(name, node)
        graph.add_edge(previous, name)
        previous = name
    graph.add_conditional_edges('verify', lambda s: 'repair' if s['errors'] and len(s['history']) < 3 else END)
    return graph.compile()


def review(data: bytes, instruction: str = DEFAULT_INSTRUCTION, *, use_model=False, variant='full',
           overrides: dict[str, int] | None = None):
    started = perf_counter()
    adviser = None
    audit = dict(ok=False, rows=[], rules={}, errors=[], attempts=0, gates={}, variant=variant,
                 mode='模型' if use_model else '离线', input_sha256=sha256(data).hexdigest())
    output = None
    try:
        if overrides is None:
            overrides = {}
        if not isinstance(overrides, dict) or any(type(v) is not int or v not in range(-1, 4)
                                                  for v in overrides.values()):
            raise ValueError('复核角色应为 -1 至 3 的整数')
        audit['overrides'] = overrides
        if variant not in ('full', 'llm', 'shallow', 'local', 'style') or (variant == 'llm' and not use_model):
            raise ValueError('未知实验组或全文基线未启用模型')
        check_package(data, validate=False)
        adviser = Adviser() if use_model else None
        state = _graph().invoke(dict(original=data, instruction=instruction, variant=variant,
                                     adviser=adviser, history=[], overrides=overrides))
        output = state['output']
        evidence = state['evidence']
        gates = {k: evidence[k] for k in ('schema','fingerprint','effective') if k in evidence}
        audit.update(ok=output is not None, rules=state['rules'], rows=state['rows'], gates=gates,
                     attempts=len(state['history']), history=state['history'], errors=state['errors'],
                     evidence=evidence, removed_prefixes=evidence.get('removed_prefixes', {}))
        if output:
            audit['output_sha256'] = sha256(output).hexdigest()
    except ValidationError:
        audit['errors'] = ['格式参数超出支持范围']
    except (ValueError, BadZipFile, XMLSyntaxError) as exc:
        audit['errors'] = [str(exc)[:500]]
    except Exception as exc:
        audit['errors'] = [f'审查中止，原件保留 ({type(exc).__name__})']
    audit['proposed_rules'] = adviser.proposed_rules if adviser else None
    audit['provider'] = adviser.provider if adviser else None
    audit.update(tokens=adviser.tokens if adviser else 0, calls=adviser.calls if adviser else 0,
                 model=adviser.model if adviser else None, elapsed_ms=round((perf_counter()-started)*1000, 2))
    return audit, output
