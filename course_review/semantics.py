"""Separate semantic decisions from structure, protected properties and allowed edits."""
import re
from copy import deepcopy

from .perception import features, prefix_level
from .special import TEX
from .outline import sibling_gap


SPECIAL = {
    'student': r'^(?:学生(?:姓名)?|作者(?:姓名)?|学号|姓名)[:：]',
    'teacher': r'^(?:指导(?:教师|老师)|导师)[:：]',
    'keywords': r'^(?:关键词|关键字|keywords?|tags?)[:：]',
    'abstract': r'^(?:中文摘要|摘要|abstract)[:：]',
    'caption': r'^(?:图|Fig\.?|Figure)\s*\d+(?:[.\-－]\d+)*(?:\s|[：:、]|$)',
    'table_caption': r'^(?:表|Table)\s*\d+(?:[.\-－]\d+)*(?:\s|[：:、]|$)',
    'reference': r'^\[\d+\]',
    'formula': r'^(?:\$\$[\s\S]+?\$\$|\\\[.+?\\\]|\\begin\{equation\*?\}.*|\$[^$]+\$)(?:\s*[（(][\d.\-]+[）)])?$',
}
LIST_MARKER = re.compile(r'^(?:[（(](?:\d+|[a-z])[）)]|(?:\d+|[a-z])[）)]|[•●▪-]\s|[ivx]+\.\s)', re.I)
STEP = re.compile(r'^\d+[、.．](?!\d)\s*(?:输入|选择|执行|点击|单击|打开|运行|安装|设置|启动|创建|保存|提交|检查|删除)')
DOT = re.compile(r'^\d+[.．](?!\d)')
TYPICAL = re.compile(r'^(需求分析|系统设计|功能测试|总结|参考文献|致谢|引言|绪论|摘要|结论)$')


def _kind(row, index, rows, spec):
    text = row['text'].strip()
    compact = re.sub(r'\s+', '', text)
    if row['toc']:
        return 'toc'
    if row['code']:
        return 'code'
    if row['paragraph']._p.xpath('.//m:oMath') and re.fullmatch(r'[（(][\d.\-]+[）)]', compact):
        return 'formula'
    for key, prefix in spec['custom'].items():
        if compact.startswith(tuple(re.sub(r'\s+', '', prefix)+mark for mark in ('：', ':'))):
            return key
    for key, pattern in SPECIAL.items():
        subject = compact if key in ('student', 'teacher', 'keywords', 'abstract') else text
        if re.match(pattern, subject, re.I):
            return key
    name = getattr(row['paragraph'].style, 'name', '') or ''
    if row['level'] and re.fullmatch(r'(Heading|标题)\s*[123]', name, re.I):
        return 'heading'
    if index < 3 and not prefix_level(text) and not row['level'] and 'title' in spec['rules']:
        following = rows[index+1]['text'] if index+1 < len(rows) else ''
        if (name in ('Title', '标题') or row['align'] == 'center'
                or re.match(r'^\s*(学生|学\s*生|作者|指导|导师)\s*[:：]', following)):
            return 'title'
    if row['numbered'] or name.lower().startswith('list') or LIST_MARKER.match(text):
        return 'list'
    if DOT.match(text) or re.match(r'^\d+、', text):
        if text.endswith(('。','；','：')) or '：' in text[:14] or STEP.match(text):
            return 'list'
        if not row['level'] and not row['bold'] and any(
                DOT.match(rows[j]['text'].strip()) and not rows[j]['level']
                for j in (index-1, index+1) if 0 <= j < len(rows)):
            return 'list'
    return 'body'


def _candidate(row, kind, numbering):
    text = row['text'].strip()
    if kind == 'list':
        return 0, False
    if kind == 'heading':
        return row['level'], False
    if kind != 'body':
        return -1, False
    if len(text) > 48 or text.endswith(('。','；','！','？','：','，')) or (
            0 < row['bold'] < 1 and re.search('[：:]', text[:14])):
        return 0, False
    if DOT.match(text) and numbering.get('2') == 'arabic':
        return 2, False
    level = prefix_level(text)
    if row['level']:
        return level or row['level'], False
    if TYPICAL.fullmatch(text):
        return 1, False
    if level and not DOT.match(text):
        return level, False
    guess = row['suggested'] or level or 2
    if row['score'] > .85 and (level or row['bold'] > .9):
        return guess, False
    return (guess if row['score'] >= .5 or level else 0), (len(text) <= 24 or .35 <= row['score'] <= .85)


def _facts(row, kind, role, reason):
    p = row['paragraph']._p
    struct = dict(automatic=row['numbered'], num_id=row['num_id'], list_level=row['ilvl'],
                  manual_list=kind == 'list' and not row['numbered'],
                  partial_bold=0 < row['bold'] < 1, formula=bool(p.xpath('.//m:oMath')),
                  hyperlink=bool(p.xpath('.//w:hyperlink')), italic=any(r['italic'] for r in row['runs']),
                  vertical=any(r['vert_align']!='baseline' for r in row['runs']))
    return dict(id=row['id'], text=row['text'], level=row['level'], role=role, kind=kind,
                structure=struct, reason=reason, issues=[], score=round(row.get('score',0),3),
                heading_style=bool(re.fullmatch(r'(Heading|标题)\s*[123]',
                    getattr(row['paragraph'].style, 'name', '') or '', re.I)),
                direct_outline=bool(p.xpath('./w:pPr/w:outlineLvl')),
                prefix_safe=bool(p.xpath('./*[not(self::w:pPr)][1][self::w:r]/w:t'))
                    and not row['numbered'] and not p.xpath('.//w:fldChar | .//w:instrText | .//w:ins | .//w:del'))


def diagnose(rows, spec, adviser, variant):
    if not rows:
        return []
    if variant == 'llm':
        answers = adviser.classify([dict(id=r['id'], text=r['text']) for r in rows])
        return [_facts(r, _kind(r,i,rows,spec), answers[r['id']], '全文模型判定') for i,r in enumerate(rows)]
    from .benchmark import train
    features(rows)
    probabilities = train().booster_.predict([r['vector'] for r in rows], num_threads=1)
    windows, results = [], []
    parents = []
    for i, (row, probability) in enumerate(zip(rows, probabilities)):
        row['score'] = .55 * row['score'] + .45 * float(probability)
        kind = _kind(row, i, rows, spec)
        role, ambiguous = _candidate(row, kind, spec['numbering'])
        reason = '结构与上下文判断'
        if ambiguous and 0 < i < len(rows)-1 and not prefix_level(row['text']):
            level = sibling_gap(rows[i-1]['text'], rows[i+1]['text'])
            if (level and spec['numbering'].get(str(level)) == 'decimal'
                    and re.fullmatch(r'[\u4e00-\u9fffA-Za-z]{2,16}', row['text'].strip())
                    and not re.match(r'^(请|将|先|再|在|本|该|此|点击|输入|执行|选择|注意)', row['text'].strip())
                    and all(not r['toc'] and not r['code'] and not r['numbered'] for r in rows[i-1:i+2])):
                role, ambiguous = level, False
                reason = '短主题夹在同父级的两个编号标题间，编号缺口唯一'
        if variant == 'local' and kind in ('body', 'heading', 'list'):
            role = (row['suggested'] or 2) if row['score'] >= .5 else 0
            reason = '仅初筛'
        elif ambiguous:
            if adviser:
                windows.append(dict(id=row['id'], text=row['text'][:160], score=round(row['score'], 2),
                                    level=role, parents=parents.copy(), numbering=spec['numbering'],
                                    prev=[r['text'][:56] for r in rows[max(0,i-2):i]],
                                    following=[r['text'][:56] for r in rows[i+1:i+3]]))
            elif not role or not (row['bold'] > .9 and len(rows) > 1):
                role = -2
        elif role > 0:
            parents = parents[:role-1] + [row['text'][:40]]
        results.append(_facts(row, kind, role, reason))
    decisions = {}
    for start in range(0, len(windows), 12):
        batch = windows[start:start+12]
        expected = {w['id'] for w in batch}
        try:
            answer = adviser.classify(batch)
            valid = (isinstance(answer, dict) and answer.keys() == expected
                     and all(type(role) is int and -2 <= role <= 3 for role in answer.values()))
        except ValueError as exc:
            if '结构化校验' not in str(exc):
                raise
            valid = False
        if not valid:
            spec['warnings'].append('模型返回的段落编号或角色无效，相关段落保留原样并等待人工确认。')
            answer = dict.fromkeys(expected, -2)
        decisions.update(answer)
    for result in results:
        if result['id'] in decisions:
            decision = decisions[result['id']]
            if len(rows) == 1 and not prefix_level(result['text']) and not result['level']:
                decision = -2
            result['role'] = decision if decision >= 0 else -2
            result['reason'] = '局部窗口语义判定'
            result['model_role'] = decision
    return results


def apply_choices(facts, overrides):
    rows = deepcopy(facts)
    if overrides.keys() - {r['id'] for r in rows}:
        raise ValueError('复核段落与当前文档不匹配，请重新上传')
    for row in rows:
        if row['id'] in overrides:
            value = overrides[row['id']]
            if row['kind'] in ('toc','code','formula') and value != -1:
                raise ValueError('目录、代码、公式仅支持保留原结构')
            row.update(role=value, reason='人工复核')
            if value < 0:
                row['kind'] = 'skip'
            elif value == 0 and row['kind'] != 'list':
                row['kind'] = 'body'
        elif row['role'] == -2:
            row.update(role=-1, kind='skip', manual_review=True)
            row['issues'].append('上下文不足，请确认段落角色')
        if row['role'] > 0:
            row['kind'] = 'heading'
    return rows


def target_rule(row, rules):
    if row['role'] > 0:
        return dict(rules.get(str(row['role']), {}))
    if row['kind'] == 'list':
        fields = {**rules.get('0', {}), **rules.get('list', {})}
        fields.pop('indent', None)
        return fields
    if row['role'] == 0:
        return dict(rules.get('0', {}))
    return dict(rules.get(row['kind'], {}))


def inspect_fields(source, row, rule):
    issues = []
    if row['kind'] == 'formula':
        # Mathematical alignment uses its own tab-stop and object readback.
        return issues
    if row['role'] > 0 and (row['role'] != row['level'] or not row['heading_style'] or not row['direct_outline']):
        issues.append('大纲级别')
    if row['role'] == 0 and row['level']:
        issues.append('大纲级别')
    for key, value in rule.items():
        if key in ('font','size','bold'):
            for run in source['runs']:
                if (run['protected'] or not run['text'].strip()
                        or TEX.fullmatch(run['text'].strip())
                        or run['run']._r.getparent() is not source['paragraph']._p):
                    continue
                if (set(run['fonts']) != {value} if key == 'font' else run[key] != value):
                    issues.append(key)
                    break
        elif key in source and (source[key] != value or (key == 'line' and source['line_rule'] != 'auto')):
            issues.append(key)
    return issues
