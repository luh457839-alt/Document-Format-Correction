"""Resolve explicit requirements and compact DOCX evidence into per-field rules."""

from collections import Counter, defaultdict
from copy import deepcopy
from io import BytesIO
import re
from typing import Literal

from docx import Document
from docx.oxml.ns import qn
from pydantic import BaseModel, Field

from .agent import ALIGN, DEFAULT_INSTRUCTION, SIZES, Adviser, Style, parse_local
from .package import check_package
from .perception import CODE_STYLE, scan


ALIASES = {
    '0': '正文|普通段落', '1': '一级标题|1级标题|标题一|H1',
    '2': '一级标题下面子标题|二级标题|2级标题|标题二|H2', '3': '三级标题|3级标题|标题三|H3',
    'title': '报告标题|论文标题|报告题目|论文题目|课题名称|文档标题|主标题|总标题|题目|标题',
    'student': '学生姓名|学生信息|学生|作者姓名', 'teacher': '指导教师|指导老师|指导导师|导师',
    'keywords': '关键词|关键字', 'abstract': '中文摘要|摘要', 'reference': '参考文献条目|参考文献',
    'caption': '图片标题|图片题注|图标题|图题注|图题|图注',
    'table_caption': '表格标题|表格题注|表标题|表题注|表题|表注',
    'code': '代码块|源代码|代码', 'formula': '数学公式|公式', 'image': '图片|图像|插图',
    'table': '表格内容|表格|表头', 'list': '列表项|列表|条目',
}
NAMES = {name.lower(): key for key, aliases in ALIASES.items() for name in aliases.split('|')}
FONTS = (r'Times New Roman|Courier New|Calibri|Arial|Consolas|Cambria|微软雅黑|华文中宋|'
         r'方正小标宋简体|仿宋_GB2312|楷体_GB2312|仿宋体?|黑体|宋体|楷体|等线|幼圆|隶书|新宋体')
SIZE = r'小[初一二三四五]号?|[初一二三四五六]号|(?<![.\d])[1-6]号'
NUMBER = r'(?:\d+(?:\.\d+)?|[一二两三四五六])'
BOLD = r'不加粗|取消加粗|非加粗|常规字重|加粗|粗体'
ALIGNMENTS = '|'.join(ALIGN)
STYLE_FIELDS = set(Style.model_fields)
SPECIAL = {
    'formula': {'align', 'number_align'}, 'image': {'align', 'fit_page', 'max_width_cm'},
    'table': {'align', 'font', 'size', 'header_bold'},
    'caption': STYLE_FIELDS | {'position'}, 'table_caption': STYLE_FIELDS | {'position'},
}


class Requirement(Style):
    target: str = Field(pattern=r'^[a-z0-9_]{1,32}$')
    origin: Literal['template', 'user']
    numbering: Literal['decimal', 'arabic', 'chinese', 'chapter', 'none'] | None = None
    header_bold: bool | None = None
    fit_page: bool | None = None
    max_width_cm: float | None = Field(None, gt=0, le=100)
    position: Literal['above', 'below'] | None = None
    number_align: Literal['right'] | None = None


class Specification(BaseModel):
    items: list[Requirement] = Field(default_factory=list, max_length=64)


def _allowed(key, fields):
    allowed = SPECIAL.get(key, STYLE_FIELDS)
    if key in ('1', '2', '3'):
        allowed = allowed | {'numbering'}
    return {k: v for k, v in fields.items() if k in allowed}


def _numbering(text):
    if re.search(r'不(?:使用|要|加|设|带|用|设置|需要)?(?:连续|自动)?编号|无编号|取消编号|去掉编号', text):
        return 'none'
    if re.search(r'第[一1]章|章号', text):
        return 'chapter'
    if re.search(r'一、|中文(?:数字)?编号|汉字编号', text):
        return 'chinese'
    if re.search(r'(?<!\d)1[.．]1(?!\d*\s*(?:倍|磅|pt))|多级编号|层级编号', text):
        return 'decimal'
    if re.search(r'(?<!\d)1[.．](?!\d)|阿拉伯数字编号', text):
        return 'arabic'
    if re.search(r'编号|自动序号', text):
        return 'decimal'


def _fields(key, text, fallback_size=None):
    result = {}
    if key == 'table' and (header := re.search(r'表头(?:文字)?(?:要求|需|为)?(' + BOLD + ')', text)):
        result['header_bold'] = header[1] in ('加粗', '粗体')
        text = text.replace(header[0], '')
    if key == 'formula' and (match := re.search(r'(?:编号|序号)\s*(?:靠右|右对齐|右侧)', text)):
        result['number_align'] = 'right'
        text = text.replace(match[0], '')
    if key == 'image':
        if match := re.search(r'(\d+(?:\.\d+)?)\s*(?:厘米|cm)', text, re.I):
            result['max_width_cm'] = float(match[1])
        if re.search(r'可用宽度|版心|页宽|页面宽度|适应页面', text):
            result['fit_page'] = True
    if key in ('caption', 'table_caption') and (match := re.search(r'(?:图|表|图片|表格)(?:的)?([上下])|([上下])方', text)):
        result['position'] = 'above' if '上' in match[0] else 'below'
    if key in ('1', '2', '3') and (numbering := _numbering(text)):
        result['numbering'] = numbering
    if match := re.search(FONTS, text, re.I):
        result['font'] = '仿宋' if match[0] == '仿宋体' else match[0]
    if match := re.search(BOLD, text.replace('不需要加粗', '不加粗')):
        result['bold'] = match[0] in ('加粗', '粗体')
    if match := re.search(ALIGNMENTS, text):
        result['align'] = ALIGN[match[0]]
    if match := re.search(SIZE, text):
        named = match[0][:2].translate(str.maketrans('123456', '一二三四五六'))
        result['size'] = SIZES[named]
    for field, keyword in [('before', '段前'), ('after', '段后'), ('indent', '首行缩进')]:
        match = re.search(keyword + r'(?:间距)?(?:为|设置为)?\s*(' + NUMBER + r')\s*个?(字符|字|磅|pt)', text, re.I)
        if match:
            count = float(match[1].translate(str.maketrans('一二两三四五六', '1223456')))
            if match[2].startswith('字'):
                size = result.get('size', fallback_size)
                if not size:
                    raise ValueError('按字符设置缩进时需要指定字号或提供模板')
                count *= size
            result[field] = count
            text = text.replace(match[0], '')
    if match := re.search(r'(\d+(?:\.\d+)?)\s*(?:磅|pt)', text, re.I):
        if '行距' not in text[max(0, match.start()-6):match.start()]:
            result['size'] = float(match[1])
    if match := re.search(r'(\d+(?:\.\d+)?)\s*倍', text):
        result['line'] = float(match[1])
    elif '单倍行距' in text:
        result['line'] = 1
    elif '双倍行距' in text:
        result['line'] = 2
    values = _allowed(key, result)
    Requirement(target=key, origin='user', **values)
    return values


def _segments(text, custom):
    text = re.sub(r'图片下方|图片下边', '图下方', text)
    text = re.sub(r'表格上方|表格上边', '表上方', text)
    aliases = {**NAMES, **{name: key for key, name in custom.items()}}
    pattern = '|'.join(map(re.escape, sorted(aliases, key=len, reverse=True)))
    matches = list(re.finditer(pattern, text, re.I))
    group = []
    for i, match in enumerate(matches):
        name = match[0].lower()
        tail = text[match.end():matches[i+1].start() if i+1 < len(matches) else None]
        group.append(aliases[name])
        if i + 1 < len(matches) and tail.strip() in ('、', '和', '及', '与', '以及'):
            continue
        for target in group:
            yield target, name + tail if name == '表头' else tail
        group.clear()


def _metadata_key(prefix, custom):
    if prefix in NAMES:
        return NAMES[prefix]
    for key, name in custom.items():
        if name == prefix:
            return key
    key = f'custom_{len(custom)+1}'
    custom[key] = prefix
    return key


def _example_role(row, text, custom, early, chinese):
    compact = re.sub(r'\s+', '', text)
    style = getattr(row['paragraph'].style, 'name', '') or ''
    if row['code']:
        return 'code'
    if compact.lower() in NAMES:
        return NAMES[compact.lower()]
    if re.match(r'[（(]?\d+[)）]|^[-•]', compact) or (row['numbered'] and not row['level']):
        return 'list'
    if re.match(r'^\[\d+\]', compact):
        return 'reference'
    if re.match(r'^[图表]\d', compact):
        return 'caption' if compact.startswith('图') else 'table_caption'
    if row['level']:
        return str(row['level'])
    if re.match(r'^(?:第[一二三四五六七八九十\d]+章|[一二三四五六七八九十]+、)', compact):
        return '1'
    if match := re.match(r'^(\d+(?:[.．]\d+){1,2})(?![.．\d])', text):
        return str(len(re.split('[.．]', match[1])))
    if re.match(r'^\d+[.．](?!\d)', text) and len(text) < 48:
        return '2' if chinese else '1'
    if re.match(r'^\d+\s+\D', text) and len(text) < 48:
        return '1'
    if match := re.match(r'^([\u4e00-\u9fff]{2,10})[：:]', compact):
        prefix = match[1]
        if prefix in NAMES or (early and prefix not in ('签字', '注意', '说明', '提示')):
            return _metadata_key(prefix, custom)
    if style.lower() == 'title' or (early and row['align'] == 'center' and row['size'] >= 16):
        return 'title'
    return '0'


def _visual(row, key):
    result = {k: row[k] for k in ('font', 'size', 'align', 'before', 'after') if row[k] != ''}
    if row['bold'] in (0, 1):
        result['bold'] = bool(row['bold'])
    if row['line_rule'] == 'auto' and .5 <= row['line'] <= 5:
        result['line'] = row['line']
    if key in ('0', 'list', 'abstract') and 0 <= row['indent'] <= 240:
        result['indent'] = round(row['indent'] * 20) / 20
    return _allowed(key, result)


EQUIVALENTS = {
    '横向居中': '居中', '居于中央': '居中', '居中排列': '居中', '排在正中': '居中',
    '居左': '靠左', '居右': '靠右', '左右对齐': '两端对齐', '两边对齐': '两端对齐',
    '粗字': '加粗', '粗排': '加粗', '加黑': '加粗', '常规体': '常规字重',
    '行距一点五倍': '1.5倍', '一倍半行距': '1.5倍', '行间距为一倍半': '1.5倍',
    '字号十二磅': '12磅', '十二磅': '12磅', '十六磅': '16磅', '十四磅': '14磅',
    '逐级编序': '多级编号', '从左边排起': '靠左', '不需要加粗': '不加粗',
}
FORMAT_TOKEN = re.compile('|'.join([*EQUIVALENTS, FONTS, SIZE, ALIGNMENTS, BOLD,
    r'段前|段后|首行缩进|单倍行距|双倍行距|连续编号|中文编号|多级编号|不编号|编号|表头|图下|表上',
    NUMBER + r'\s*个?(?:磅|pt|厘米|cm|字符|倍)', r'(?<!\d)1[.．](?:1[.．]1|1)?|一、|第一章']), re.I)


def _excerpt(text):
    # Never include names, school, prose or raw cell values in the model request.
    return ' '.join(match[0] for match in FORMAT_TOKEN.finditer(text))[:128]


def _object_examples(doc, guidance, excerpts, custom, known):
    """Read isolated run samples through the existing cascade on a temporary document body."""
    samples = []
    body = doc.element.body
    for index, p in enumerate(doc.paragraphs, 1):
        if p._p.xpath('./w:r/w:drawing'):
            key = 'image'
        elif p._p.xpath('./m:oMath | ./m:oMathPara'):
            key = 'formula'
        elif CODE_STYLE.search(getattr(p.style, 'name', '') or '') and p.text.strip():
            key = 'code'
        else:
            continue
        samples.append((key, p._p, f'P{index}', False))
    for index, table in enumerate(doc.tables, 1):
        specifications = False
        metadata_rows = []
        for i, row in enumerate(table.rows):
            cells = [cell.text.strip() for cell in row.cells]
            if len(cells) < 2:
                continue
            target = re.sub(r'[\s：:]', '', cells[0]).lower()
            part = '，'.join(cells[1:])
            if re.fullmatch(r'[\u4e00-\u9fff]{2,10}', target) and cells[0].endswith(('：', ':')):
                metadata_rows.append((target, row.cells[0].paragraphs[0]._p, f'T{index}R{i+1}'))
            if target in NAMES and _excerpt(part):
                key = NAMES[target]
                guidance.append((key, _fields(key, part), f'T{index}R{i+1}'))
                excerpts[key].append(_excerpt(part))
                specifications = True
        if specifications:
            continue
        if len(metadata_rows) >= 2:
            for label, node, ref in metadata_rows:
                key = _metadata_key(label, custom)
                if key not in known:
                    samples.append((key, node, ref, False))
            continue
        for i, row in enumerate(table.rows[:3]):
            for cell in row.cells[:3]:
                if cell.text.strip():
                    samples.append(('table', cell.paragraphs[0]._p, f'T{index}R{i+1}', i == 0))
        if table.alignment is not None:
            yield 'table', {'align': ('left', 'center', 'right')[int(table.alignment)]}, f'T{index}'
    if not samples:
        return
    # The Document belongs only to the disposable template parse. Neutralize the
    # code style name filter while retaining all inherited run and paragraph values.
    for index, style in enumerate(doc.styles):
        if CODE_STYLE.search(style.name or ''):
            style.name = f'Sample{index}'
    body.clear_content()
    metadata = {}
    for index, (key, node, ref, header) in enumerate(samples):
        element = deepcopy(node)
        anchor = f'{index + 1:08X}'
        element.set(qn('w14:paraId'), anchor)
        metadata[anchor] = key, ref, header
        body.insert_element_before(element, 'w:sectPr')
    for p in doc.paragraphs:
        if not p.text.strip():
            p.text = '占位'
    for row in scan(doc):
        key, ref, header = metadata[row['id']]
        fields = _visual(row, key)
        if key == 'table':
            fields.pop('align', None)
            if header:
                fields = {'header_bold': row['bold'] == 1}
        yield key, fields, ref


def _template_evidence(data, custom):
    check_package(data, validate=False)
    doc = Document(BytesIO(data))
    rows = scan(doc)
    examples, guidance, excerpts = [], [], defaultdict(list)
    started = chinese = False
    for index, row in enumerate(rows):
        text = row['text'].strip()
        if row['toc'] or not text:
            continue
        hint = re.search(r'[（(]((?:[^（）()\n]|[（(][^（）()\n]*[）)]){1,120})[)）]\s*$', text)
        if hint and not FORMAT_TOKEN.search(hint[1]):
            hint = None
        sample = text[:hint.start()].strip() if hint else text
        ref = row['id']
        if not hint and len(text) <= 240:
            statements = [(key, part) for key, part in _segments(text, custom) if _excerpt(part)]
            if statements:
                for key, part in statements:
                    guidance.append((key, _fields(key, part), ref))
                    excerpts[key].append(_excerpt(part))
                continue
        key = _example_role(row, sample, custom, not started and index < 12, chinese)
        if hint and '一级标题下面子标题' in hint[1]:
            key = '2'
        elif hint and key == '0' and not started and index < 3 and '居中' in hint[1] and '正文' not in hint[1]:
            key = 'title'
        if key in ('1', '2', '3'):
            started = True
        if key == '1' and re.match(r'^[一二三四五六七八九十]+、', text):
            chinese = True
        fields = _visual(row, key)
        if key in ('1', '2', '3'):
            if re.match(r'^\d+(?:[.．]\d+)+', sample):
                fields['numbering'] = 'decimal'
            elif re.match(r'^\d+[.．]', sample):
                fields['numbering'] = 'arabic'
            elif re.match(r'^[一二三四五六七八九十]+、', sample):
                fields['numbering'] = 'chinese'
            elif re.match(r'^第[一二三四五六七八九十\d]+章', sample):
                fields['numbering'] = 'chapter'
        if hint and sample.lower() in NAMES:
            # A label such as 正文（小四宋体） is a statement, not a sample paragraph.
            fields = {}
        if fields:
            examples.append((key, fields, ref))
        if hint:
            guidance.append((key, _fields(key, hint[1], fields.get('size')), ref))
            excerpts[key].append(_excerpt(hint[1]))
    examples.extend(_object_examples(doc, guidance, excerpts, custom, {k for k, _, _ in examples}))
    return examples, guidance, {k: list(dict.fromkeys(v))[:4] for k, v in excerpts.items()}


def _aggregate(evidence, origin, sources):
    votes = defaultdict(lambda: defaultdict(list))
    for key, fields, ref in evidence:
        for field, value in fields.items():
            votes[key][field].append((value, ref))
    result = {}
    for key, fields in votes.items():
        result[key] = {}
        for field, items in fields.items():
            chosen = Counter(value for value, _ in items).most_common(1)[0][0]
            ref = next(ref for value, ref in items if value == chosen)
            result[key][field] = chosen
            sources.setdefault(key, {})[field] = f'{origin} {ref}'
    return result


def _parse_user(text, custom, existing):
    result = {}
    for key, part in _segments(text, custom):
        fields = _fields(key, part, existing.get(key, {}).get('size'))
        if fields:
            result.setdefault(key, {}).update(fields)
    return result


def _ask(adviser, instruction, examples, excerpts, custom):
    prompt = ('解析中文排版规范，只提取有证据的属性。user仅指用户要求，template仅指模板书面说明。'
              '示例只作上下文，不推测缺失规则。target用0正文、1/2/3标题、title题名、student学生、'
              'teacher导师、caption图题、table_caption表题、table表格、image图片、formula公式、'
              'code代码、list列表、abstract摘要、keywords关键词、reference文献或已有custom键。'
              '使用磅、倍数行距、厘米图宽。三号16，四号14，小四12，五号10.5。'
              '连续多级编号为decimal，1.为arabic，一、为chinese，第一章为chapter。')
    data = dict(user=instruction, examples=examples, template=excerpts, custom_keys=list(custom))
    response = adviser.ask(Specification, prompt, data)
    proposals = {'user': {}, 'template': {}}
    for item in response.items:
        if item.target not in ALIASES and item.target not in custom:
            continue
        fields = _allowed(item.target, item.model_dump(exclude_none=True))
        if fields:
            proposals[item.origin].setdefault(item.target, {}).update(fields)
    adviser.proposed_rules = proposals
    return proposals


def _integrate(proposals, evidence, parsed, origin, warnings):
    """Accept a missing model property only if its value matches the same target's wording."""
    accepted = set()
    for key, fields in proposals.items():
        verified = {}
        for part in evidence.get(key, []):
            for phrase, explicit in EQUIVALENTS.items():
                part = part.replace(phrase, explicit)
            try:
                verified.update(_fields(key, part, parsed.get(key, {}).get('size')))
            except ValueError:
                # A compact excerpt can omit units or context required for validation.
                continue
        for field, value in fields.items():
            current = parsed.get(key, {}).get(field)
            if current is not None:
                if current != value:
                    warnings.append(f'{key}.{field} 模型建议 {value} 与{origin} {current} 冲突，保留明确要求')
            elif verified.get(field) == value:
                parsed.setdefault(key, {})[field] = value
                accepted.add((key, field))
            else:
                warnings.append(f'{key}.{field} 模型建议缺少{origin}依据，已忽略')
    return accepted


def _split_numbering(rules):
    return ({key: {k: v for k, v in style.items() if k != 'numbering'} for key, style in rules.items()
             if style.keys() - {'numbering'}},
            {key: style['numbering'] for key, style in rules.items() if 'numbering' in style})


def resolve(instruction: str, template: bytes | None, adviser: Adviser | None) -> dict:
    """Resolve each property independently. Keep numbering out of paragraph style dictionaries."""
    text = instruction.strip()
    custom, sources, warnings, conflicts = {}, {}, [], []
    examples, written, excerpts = {}, {}, {}
    if template is not None:
        samples, guidance, excerpts = _template_evidence(template, custom)
        examples = _aggregate(samples, '模板示例', sources)
        written = _aggregate(guidance, '模板说明', sources)
        if not examples and not written and not excerpts:
            raise ValueError('模板中没有可识别的排版规则')
    elif not text:
        text = DEFAULT_INSTRUCTION
    proposals = None
    try:
        simple = parse_local(text)
    except ValueError:
        simple = None
    if adviser and (template is not None or simple is None):
        proposals = _ask(adviser, text, examples, excerpts, custom)
        for key, field in _integrate(proposals['template'], excerpts, written, '模板说明', warnings):
            sources.setdefault(key, {})[field] = '模板说明（模型解析并核对）'
    template_values = {k: v.copy() for k, v in examples.items()}
    for key, fields in written.items():
        for field, value in fields.items():
            old = template_values.setdefault(key, {}).get(field)
            if old is not None and old != value:
                warnings.append(f'{key}.{field} 模板说明 {value} 覆盖示例 {old}')
            template_values[key][field] = value
    user = simple or _parse_user(text, custom, template_values)
    if adviser and template is None and simple:
        user = adviser.rules(text)
        for key, fields in adviser.proposed_rules.items():
            for field, value in fields.items():
                if user.get(key, {}).get(field) != value:
                    warnings.append(f'{key}.{field} 模型建议 {value} 与明确要求不符，已忽略')
    accepted = set()
    if proposals:
        segments = defaultdict(list)
        for key, part in _segments(text, custom):
            segments[key].append(part)
        accepted = _integrate(proposals['user'], segments, user, '用户指令', warnings)
    if text and not user and not (template and re.fullmatch(r'(按|参照|使用|套用)(照)?模板(排版|格式)?', text)):
        raise ValueError('未解析出明确的排版要求，请指定目标和格式')
    if not user and not template_values:
        raise ValueError('模板中没有可识别的排版规则')
    combined = parse_local(DEFAULT_INSTRUCTION) if template is not None else {}
    for key, defaults in combined.items():
        for field in defaults:
            sources.setdefault(key, {}).setdefault(field, '默认规范')
    for key, fields in template_values.items():
        combined.setdefault(key, {}).update(fields)
    # List text inherits the user's explicit body properties. A list-specific
    # user rule is more precise. Numbering and indentation belong to Word.
    if 'list' in template_values and '0' in user:
        listed = user.setdefault('list', {})
        for field in ('font', 'size', 'bold', 'line', 'before', 'after'):
            if field in user['0']:
                listed.setdefault(field, user['0'][field])
    for key, fields in user.items():
        for field, value in fields.items():
            old = template_values.get(key, {}).get(field)
            if old is not None and old != value:
                conflicts.append(dict(target=key, field=field, template=old, user=value))
                warnings.append(f'{key}.{field} 用户指令 {value} 覆盖模板 {old}')
            combined.setdefault(key, {})[field] = value
            sources.setdefault(key, {})[field] = '用户指令' if instruction.strip() else '默认规范'
            if (key, field) in accepted:
                sources[key][field] = '用户指令（模型解析并核对）'
    rules, numbering = _split_numbering(combined)
    template_rules, template_numbering = _split_numbering(template_values)
    return dict(rules=rules, template_rules=template_rules, numbering=numbering,
                template_numbering=template_numbering, custom=custom, warnings=warnings,
                sources=sources, conflicts=conflicts)
