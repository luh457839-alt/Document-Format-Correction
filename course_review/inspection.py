"""Read-only, scoped structural and formatting checks on a DOCX snapshot."""

from collections import Counter, defaultdict
from io import BytesIO
import re
from typing import Literal

from docx import Document
from pydantic import BaseModel, ConfigDict, Field

from .agent import Adviser
from .comparison import _blocks
from .outline import _match_style, _number, topology
from .perception import prefix_level, scan
from .semantics import diagnose, target_rule
from .special import TEX
from .specification import ALIASES, FORMAT_TOKEN, _segments, resolve


class InspectionIntent(BaseModel):
    model_config = ConfigDict(extra='forbid')
    checks: list[Literal['format', 'outline', 'numbering', 'toc', 'captions', 'references',
                         'bibliography', 'consistency']] = Field(max_length=8)


LABELS = dict(format='明确格式要求', outline='标题层级与伪标题', numbering='章节编号连续性',
              toc='目录与正文标题对应', captions='图表题注与编号', references='图表与正文引用',
              bibliography='参考文献条目与编号', consistency='同类段落格式一致性')
FIELDS = dict(font='字体', size='字号', bold='加粗', italic='斜体', underline='下划线',
              line='行距', align='对齐方式', indent='首行缩进', before='段前间距', after='段后间距',
              position='题注位置', header_bold='表头加粗', number_align='公式编号对齐',
              max_width_cm='图片宽度上限', fit_page='图片页宽限制')
CONTENT = re.compile(r'润色|错别字|错字|拼写|语法|语病|校对|改写|翻译|续写|查重|抄袭|剽窃|'
                     r'概括|总结内容|总结全文|摘要生成|生成摘要|评价内容|内容质量|合理性|逻辑性|'
                     r'论点|论证|观点|事实核查|学术水平|给分|打分|内容是否|内容评价|内容审查|语义检查|'
                     r'内容分析|分析内容|抄写|生成内容|概述|文章质量|摘要质量|评估内容|文笔|病句|标点错误|'
                     r'语言表达|拼写错误|推理|代码错误|proofread|rewrite|summariz|grammar|spelling', re.I)
STANDARD = re.compile(r'公文|国标|国家标准|行业标准|学校规范|校规|\bGB\s*/?T?\s*\d|APA\b|MLA\b|IEEE\b', re.I)
CAPTION = re.compile(r'^(图|表|Fig\.?|Figure|Table)\s*(\d+(?:[.．\-－]\d+)*)', re.I)
MENTION = re.compile(r'(图|表|Fig\.?|Figure|Table)\s*(\d+(?:[.．\-－]\d+)*)', re.I)
BIB = re.compile(r'^\s*[\[［](\d+)[\]］]')
CITATION = re.compile(r'[\[［](\d+(?:\s*[,，、\-–]\s*\d+)*)[\]］]')
PAGE = re.compile(r'(?:\t|[.．·…]{2,}|\s+)\s*(?:\d{1,4}|[ivxlcdm]+)\s*$', re.I)


def _caption(block):
    if block['kind'] != 'paragraph' or block.get('toc'):
        return None
    match = CAPTION.match(block['text'].strip())
    if not match or re.search(r'^(?:所示|显示|给出|说明|表明|为|中|是|可见)', match.string[match.end():].strip()):
        return None
    return _caption_key(match)


def _caption_key(match):
    kind = 'table' if match[1].lower() in ('表', 'table') else 'image'
    return kind, re.sub(r'[.．－]', '-', match[2])


def _scope(blocks, scope):
    if not isinstance(scope, dict) or scope.keys() - {'type', 'ids'}:
        raise ValueError('审查范围格式无效')
    kind = scope.get('type', 'all')
    ids = scope.get('ids', [])
    if kind not in ('all', 'selection', 'chapter', 'headings', 'tables', 'images'):
        raise ValueError('未知审查范围')
    index = {b['id']: i for i, b in enumerate(blocks)}
    if (not isinstance(ids, list) or any(not isinstance(key, str) or key not in index for key in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError('段落或对象编号与当前文档不匹配')
    if not ids and kind in ('chapter', 'selection'):
        raise ValueError('请先选择章节或段落')
    selected = set(ids or index.keys())
    if kind == 'chapter':
        start = index[ids[0]]
        level = blocks[start]['level'] or prefix_level(blocks[start]['text'])
        if not level or blocks[start].get('toc') or blocks[start]['kind'] != 'paragraph':
            raise ValueError('请从章节标题开始选择')
        end = start + 1
        while end < len(blocks):
            b = blocks[end]
            candidate = b['level']
            if not candidate and not b.get('toc') and re.match(r'^(?:第.+章|[一二三四五六七八九十]+、|\d+(?:\.\d+)*\s)', b['text']):
                candidate = prefix_level(b['text'])
            if candidate and candidate <= level:
                break
            end += 1
        chapter = {b['id'] for b in blocks[start:end]}
        if selected - chapter:
            raise ValueError('所选内容跨越章节边界')
        return chapter if len(ids) == 1 else selected
    if kind in ('tables', 'images'):
        obj = kind[:-1]
        selected &= {b['id'] for b in blocks if b['kind'] == obj or (_caption(b) or ('',))[0] == obj}
    return selected


def _parse(text, template, scope, audit):
    checks = set()
    objects = bool(re.search(r'图表|表格|图片|插图|图题|表题|题注|图注|表注|图号|表号', text))
    bibliography = bool(re.search(r'参考文献|文献条目|文献格式|文献编号|引文', text))
    headings = bool(re.search(r'标题|章节|大纲|层级|跳级|伪标题|章号|节号|目录', text))
    if '目录' in text:
        checks.add('toc')
    if headings or scope == 'headings':
        checks.add('outline')
    if re.search(r'编号|序号|断号|跳号|漏号|重号', text) and (
            headings or not objects and not bibliography):
        checks.add('numbering')
    if bibliography:
        checks.add('bibliography')
    if objects or scope in ('images', 'tables'):
        checks.add('captions')
        if re.search(r'引用|提及|提到|参照', text):
            checks.add('references')
    if STANDARD.search(text):
        audit['unsupported'].append('未内置指定标准的完整条款，仅可核对已提供的格式和可识别结构。')
    if re.search(r'页码|页边距|分页|页眉|页脚|纸张|分栏', text):
        audit['unsupported'].append('分页、目录页码和页面设置需结合实际渲染另行核对。')
    if re.search(r'三线表|边框|环绕|裁剪|分辨率|固定行距|固定值', text):
        audit['unsupported'].append('表格边框、图片环绕与裁剪、图像质量和固定值行距暂未自动检查。')
    style_text = re.sub(r'(?:编号|序号)(?:是否)?(?:连续|正确|一致|规范|有误|有跳号|有断号)', '', text)
    style_text = re.sub(r'是否(?:为|是)?|有没有|请检查|请核对', '', style_text)
    style_text = re.sub(r'标题(?:的)?编号[，。、；\s]*$', '标题', style_text)
    style_text = re.sub(r'各级标题|所有标题|全部标题', '一级标题、二级标题、三级标题', style_text)
    spec = dict(rules={}, sources={}, warnings=[], custom={}, numbering={})
    pattern = re.sub(r'(?<!连续)(?<!多级)(?<!中文)(?<!不)编号', '', style_text)
    explicit = bool(FORMAT_TOKEN.search(pattern) or re.search(r'图下|表上|图上|表下|上方|下方|版心|可用宽度', text))
    if explicit:
        if not list(_segments(style_text, {})):
            prefix = {'images': '图片', 'tables': '表格', 'headings': '一级标题、二级标题、三级标题'}.get(scope, '正文')
            style_text = prefix + style_text
        if scope == 'headings' and not re.search(r'[一二三123]级标题|[Hh][123]', style_text):
            style_text = style_text.replace('标题', '一级标题、二级标题、三级标题')
        if not re.search(r'连续编号|多级编号|中文编号|不编号|编号采用|编号使用|章号|序号采用', text):
            style_text = re.sub(r'(?<!公式)编号(?!右对齐|靠右)', '', style_text)
        try:
            spec = resolve(style_text, template, None)
        except ValueError as exc:
            if template is not None:
                spec = resolve('', template, None)
            audit['unsupported'].append(str(exc))
    elif template is not None:
        spec = resolve('', template, None)
    if template is not None:
        # Defaults used by a repair job are not a supplied inspection standard.
        spec['rules'] = {key: {name: value for name, value in fields.items()
                              if spec['sources'][key][name] != '默认规范'}
                         for key, fields in spec['rules'].items()}
        spec['rules'] = {key: values for key, values in spec['rules'].items() if values}
    for key, part in _segments(style_text, spec['custom']):
        for field, pattern in [('italic', '斜体'), ('underline', '下划线')]:
            match = re.search(r'(不使用|不加|无|取消|非)?' + pattern, part)
            if match:
                spec['rules'].setdefault(key, {})[field] = not match[1]
                spec['sources'].setdefault(key, {})[field] = '用户指令'
    if spec['rules']:
        checks.add('format')
    if spec['numbering']:
        checks.add('numbering')
    if re.search('统一|不一致|一致性', text) and not ('toc' in checks or objects):
        checks.add('consistency')
    if ('正文' in text or bibliography or headings) and '格式' in text and not spec['rules']:
        checks.add('consistency')
    if re.search(r'模板|标准|规范', text) and template is None and not spec['rules'] and not audit['unsupported']:
        audit['unsupported'].append('未提供标准样例或具体属性，无法判定规范符合性。')
    if not checks and re.search('格式|排版|结构|规范', text):
        checks.update(('outline', 'numbering', 'toc', 'captions', 'bibliography', 'consistency'))
    if not checks:
        audit['unsupported'].append('未能匹配明确的排版或结构检查项。')
        raise ValueError('请指定要检查的格式属性或文档结构')
    audit['warnings'].extend(spec['warnings'])
    audit['rules'] = spec['rules']
    return checks, spec


def _actual(block, field):
    if field in ('font', 'size', 'bold', 'italic', 'underline', 'color'):
        values = []
        for run in block['runs']:
            if (not run['text'].strip() or run.get('math') or run.get('link') or run['vertical'] != 'baseline'
                    or TEX.fullmatch(run['text'].strip())):
                continue
            values.extend((run.get('fonts') or [run['font']]) if field == 'font' else [run[field]])
        distinct = list(dict.fromkeys(values))
        if len(distinct) == 1:
            return distinct[0]
        return distinct or None
    if field == 'max_width_cm':
        return block.get('width_cm')
    if field == 'line' and block['line_rule'] != 'auto':
        return '固定或最小行距'
    return block.get(field)


def _format(blocks, spec, selected, emit, audit):
    matched = set()
    for block in blocks:
        if block['id'] not in selected:
            continue
        key = block['role_key']
        if key in ('0', 'list'):
            rule = target_rule(dict(kind='list' if key == 'list' else 'body', role=0), spec['rules'])
        else:
            rule = spec['rules'].get(key, {})
        for field, expected in rule.items():
            origin = key if field in spec['rules'].get(key, {}) else '0'
            matched.add(origin)
            source = spec['sources'][origin][field]
            actual = _actual(block, field)
            if actual == expected or (field == 'max_width_cm' and actual is not None and actual <= expected):
                continue
            label = ALIASES.get(origin, spec['custom'].get(origin, origin)).split('|')[0]
            if origin == '2':
                label = '二级标题'
            reason = f'{label}的{FIELDS.get(field, field)}与指定格式不一致'
            emit(block, field, actual, expected, reason, source,
                 'yellow' if actual is None else 'red')
    if not matched:
        audit['warnings'].append('选区内未找到可按指定格式检查的内容。')
    for key in sorted(spec['rules'].keys() - matched):
        if any(value.startswith('用户') for value in spec['sources'][key].values()):
            label = {'0': '正文', '1': '一级标题', '2': '二级标题', '3': '三级标题'}.get(key, key)
            audit['warnings'].append(f'所选范围内未定位到目标 {label} 的可核对属性。')


def _consistency(blocks, selected, emit, audit, text):
    groups = defaultdict(list)
    roles = {'0', '1', '2', '3', 'reference', 'list'}
    if '正文' in text and '标题' not in text:
        roles = {'0', 'list'}
    elif '参考文献' in text and '标题' not in text:
        roles = {'reference'}
    elif '标题' in text:
        roles = {'1', '2', '3'}
    for block in blocks:
        if block['id'] in selected and block['role_key'] in roles:
            groups[block['role_key']].append(block)
    comparable = False
    for items in groups.values():
        if len(items) < 2:
            continue
        comparable = True
        for field in ('size', 'font', 'align', 'line'):
            value, count = Counter(b[field] for b in items).most_common(1)[0]
            if count <= len(items) / 2:
                if count < len(items):
                    emit(items[-1], field, list(dict.fromkeys(b[field] for b in items)), '需确认基准',
                         '同类段落存在多种格式，无占多数的样式', '范围内同类段落', 'yellow')
                continue
            for block in items:
                if block[field] != value:
                    emit(block, field, block[field], value, f'同类段落中 {count}/{len(items)} 使用该值',
                         '范围内同类段落', 'yellow')
    if not comparable:
        audit['warnings'].append('选区内同类段落不足，无法建立格式基准。')


def _outline(blocks, spec, checks, emit, audit):
    candidates = []
    for block in blocks:
        key = block['role_key']
        if key not in ('1', '2', '3'):
            continue
        level = int(key)
        text = (block['number'] + ' ' + block['text']).strip()
        if 'outline' in checks and not block['level']:
            emit(block, 'role', 0, level, '短段落带有章节编号或标题特征，缺少相应大纲级别',
                 block.get('reason', '标题特征'), 'yellow')
        if block['number'] and block['text'].strip().startswith(block['number']):
            emit(block, 'numbering', text[:30], '单一编号', '自动编号可能与手敲前缀重复', '编号定义', 'yellow')
        if 'outline' in checks and block['level'] and (len(text) > 80 or text.endswith(('。', '；'))):
            emit(block, 'role', level, '核对是否应为正文', '大纲标题包含完整长句，可能误用了标题样式',
                 '现有大纲及句式', 'yellow')
        candidates.append(dict(text=text, role=level, issues=[], heading_style=True, block=block))
    if not candidates:
        audit['warnings'].append('未定位到可核对的章节标题。')
    topology(candidates)
    last, previous, ancestors = 0, {}, {}
    numbered = 0
    for item in candidates:
        b = item['block']
        level = int(b['role_key'])
        if 'outline' in checks and level > last + 1:
            emit(b, 'role', level, last + 1, '章节层级跳级，缺少上级标题', '文档大纲')
        last = level
        ancestors = {k: v for k, v in ancestors.items() if k < level}
        if 'numbering' in checks:
            style = spec['numbering'].get(str(level))
            number = _number(item['text'])
            numbered += bool(number)
            if style and ((style == 'none' and number) or (style != 'none' and not _match_style(item, style))):
                emit(b, 'numbering', number or None, style, '标题编号与指定编号规则不一致',
                     spec['sources'][str(level)]['numbering'])
            parent = level, tuple(ancestors.values()), tuple(number[:-1])
            if number and parent in previous and number[-1] != previous[parent] + 1:
                emit(b, 'numbering', number, [*number[:-1], previous[parent]+1], '同级编号重复或不连续', '章节编号')
            elif item.get('number_conflict') and '缺失' not in item['number_conflict']:
                emit(b, 'numbering', number, '同级递增且父级一致', item['number_conflict'], '章节编号')
            if number:
                previous[parent] = number[-1]
        ancestors[level] = b['id']
    if 'numbering' in checks and not numbered and not spec['numbering']:
        audit['warnings'].append('没有可识别的章节编号，无法检查连续性。')
    if 'toc' in checks:
        titles = {re.sub(r'\s+', '', item['text']): item for item in candidates}
        entries = [b for b in blocks if b.get('toc') and not re.fullmatch(r'目\s*录', b['text'].strip())]
        if not entries:
            audit['unsupported'].append('未提取到可比对的目录条目，自动目录域需在 Word 中核实。')
        represented = set()
        last_index = -1
        for entry in entries:
            title = PAGE.sub('', entry['text'].strip())
            name = re.sub(r'\s+', '', title)
            if name not in titles:
                emit(entry, 'toc', title[:64], '正文同名标题', '目录项与正文章节文字或编号不一致',
                     '目录和大纲对照', 'yellow')
                continue
            current = titles[name]['block']['index']
            if current <= last_index:
                emit(entry, 'toc', title[:64], '按正文顺序排列', '目录项重复或与正文标题顺序不一致',
                     '目录和大纲对照', 'yellow')
            represented.add(name)
            last_index = current
        levels = {titles[name]['role'] for name in represented}
        for name, item in titles.items():
            if name not in represented and item['role'] in levels:
                emit(item['block'], 'toc', item['text'][:64], '对应目录项', '同级其他标题收录于目录，本标题未匹配',
                     '目录和大纲对照', 'yellow')


def _captions(blocks, checks, spec, emit, audit):
    mentioned = defaultdict(list)
    labels = defaultdict(list)
    objects = []
    for i, b in enumerate(blocks):
        key = _caption(b)
        if key:
            labels[key].append(b)
        elif b['kind'] in ('image', 'table'):
            objects.append((i, b))
        elif b['kind'] == 'paragraph' and not b.get('toc'):
            for match in MENTION.finditer(b['text']):
                mentioned[_caption_key(match)].append(b)
    if not objects and not labels:
        audit['warnings'].append('文档中未识别到图片、表格或相应题注。')
    coupled = set()
    for i, obj in objects:
        kind = obj['kind']
        name = '图题' if kind == 'image' else '表题'
        role = 'caption' if kind == 'image' else 'table_caption'
        preferred = spec['rules'].get(role, {}).get('position')
        choices = []
        for j in (i - 1, i + 1):
            if 0 <= j < len(blocks) and (_caption(blocks[j]) or ('',))[0] == kind:
                choices.append((blocks[j], 'above' if j < i else 'below'))
        if not choices:
            emit(obj, 'caption', None, name, '对象前后均未见相邻编号题注', '图表邻接关系', 'yellow')
            continue
        expected = preferred or ('below' if kind == 'image' else 'above')
        entry, location = next((item for item in choices if item[1] == expected), choices[0])
        if entry['id'] in coupled:
            emit(obj, 'caption', entry['text'][:45], '独立题注', '同一题注邻接多个对象，请核对归属',
                 '图表邻接关系', 'yellow')
        coupled.add(entry['id'])
        if not preferred and location != expected:
            emit(entry, 'position', location, expected, '常见排版为图下表上，请核对适用规范', '图表排版惯例', 'yellow')
    previous = {}
    for (kind, number), entries in labels.items():
        prefix, _, last = number.rpartition('-')
        key = kind, prefix
        if len(last) > 9:
            continue
        actual = int(last)
        expected = previous.get(key, 0) + 1
        if actual != expected:
            emit(entries[0], 'numbering', number, f'{prefix}-{expected}' if prefix else str(expected),
                 '同类题注编号未依次递增', '题注编号序列', 'yellow' if key not in previous else 'red')
        previous[key] = actual
        for j, entry in enumerate(entries):
            if j:
                emit(entry, 'numbering', number, '唯一编号', '相同类别与编号已出现', '题注编号序列')
            if entry['id'] not in coupled:
                emit(entry, 'caption', entry['text'][:45], '相邻图表', '题注未能唯一匹配到邻近对象',
                     '图表邻接关系', 'yellow')
            if 'references' in checks and (kind, number) not in mentioned:
                emit(entry, 'reference', None, '正文引用', '正文未找到对应图表编号的文字引用', '正文引用检索', 'yellow')
    if 'references' in checks:
        for (kind, number), mentions in mentioned.items():
            if (kind, number) not in labels:
                for b in mentions:
                    emit(b, 'reference', ('图' if kind == 'image' else '表') + number, '对应题注',
                         '正文提到的编号没有对应题注', '正文与题注对照')


def _bibliography(blocks, emit, audit, instruction):
    entries = defaultdict(list)
    citations = defaultdict(list)
    section = False
    last = 0
    for b in blocks:
        if b['kind'] != 'paragraph' or b.get('toc'):
            continue
        text = b['text'].strip()
        if re.fullmatch(r'(?:\d+[.、]?\s*)?参考文献[:：]?', text):
            section = True
            continue
        if b['level']:
            section = False
        match = BIB.match(text)
        if match or (section and b.get('number')):
            label = match[1] if match else b['number'].strip('[]、. ')
            if not label.isdecimal() or len(label) > 9:
                continue
            n = int(label)
            if n != last + 1:
                emit(b, 'numbering', n, last + 1, '参考文献序号重复或不连续', '参考文献序列')
            entries[n].append(b)
            last = n
            b['role_key'] = 'reference'
            continue
        if section and text:
            emit(b, 'numbering', None, '参考文献序号', '参考文献部分未找到可识别的条目编号',
                 '参考文献序列', 'yellow')
            b['role_key'] = 'reference'
        else:
            for citation in CITATION.finditer(text):
                for item in re.split('[,，、]', citation[1]):
                    labels = [int(s) for s in re.findall(r'\d+', item) if len(s) <= 9]
                    if len(labels) == 2 and 0 < labels[1] - labels[0] < 100:
                        labels = range(labels[0], labels[1]+1)
                    for n in labels:
                        citations[n].append(b)
    if not entries:
        audit['warnings'].append('未识别到带序号的参考文献条目。')
    if re.search(r'引用|引文|交叉|对应', instruction):
        for n in sorted(citations.keys() - entries.keys()):
            emit(citations[n][0], 'reference', f'[{n}]', '对应文献', '正文有引用，文末缺少对应条目', '引文与文献对照')
        for n in sorted(entries.keys() - citations.keys()):
            emit(entries[n][0], 'reference', f'[{n}]', '正文引用', '未找到该序号的正文引用', '引文与文献对照', 'yellow')
    if '格式' in instruction and '参考文献' in instruction and not audit['rules'].get('reference'):
        audit['unsupported'].append('文献著录细则未提供，可核对序号和同类条目的排版一致性。')


def _classify(data, blocks, selected, spec, adviser):
    rows = scan(Document(BytesIO(data)))
    # Context outside the scope is used only by deterministic checks, never sent to the model.
    local = diagnose(rows, spec, None, 'full') if rows else []
    facts = {row['id']: row for row in local}
    if adviser:
        subset = [r for r in rows if r['id'] in selected and not r['code'] and not r['toc']]
        if any(facts[r['id']]['role'] == -2 for r in subset):
            for row in diagnose(subset, spec, adviser, 'full'):
                if facts[row['id']]['role'] == -2:
                    facts[row['id']] = row
    for b in blocks:
        key = b['kind']
        fact = facts.get(b['id'])
        if key == 'paragraph':
            key = '0'
            if fact:
                b['reason'] = fact['reason']
                if fact['kind'] not in ('body', 'heading'):
                    key = fact['kind']
                elif b['level'] or fact['role'] > 0:
                    key = str(b['level'] or fact['role'])
                elif fact['role'] == -2 and b['bold'] and len(b['text']) <= 24:
                    key = str(prefix_level(b['text']) or 1)
            if b['style'].lower() in ('title', '标题'):
                key = 'title'
            if caption := _caption(b):
                key = 'caption' if caption[0] == 'image' else 'table_caption'
            elif key in ('caption', 'table_caption'):
                key = '0'
        b['role_key'] = key


def inspect_document(data: bytes, instruction: str, template: bytes | None, use_model: bool, scope: dict,
                     *, model_id=None, site=None) -> dict:
    """Audit only selected formatting and structural properties, without materializing a DOCX."""
    audit = dict(findings=[], checked=[], unsupported=[], summary='', rules={}, warnings=[], errors=[],
                 ok=False, tokens=0, calls=0, model=None, provider=None)
    adviser = None
    try:
        text = instruction.strip()
        if CONTENT.search(text):
            audit['unsupported'].append('校对、改写和内容质量评估超出格式及结构审查范围。')
            raise ValueError('请仅提交文档格式与结构方面的检查要求。')
        if not text and template is None:
            raise ValueError('请填写审查要求或上传模板')
        blocks = _blocks(data, previews=False)
        for block in blocks:
            block['id'] = block['identifier']
        selected = _scope(blocks, scope)
        kind = scope.get('type', 'all')
        checks, spec = _parse(text, template, kind, audit)
        if use_model and selected:
            if site:
                adviser = Adviser(model_id, site=site)
                audit['model_site'] = site.public()
            else:
                adviser = Adviser(model_id) if model_id else Adviser()
            intent = adviser.ask(InspectionIntent, '仅识别文档排版和结构检查类别，禁止内容评价。'
                                 'format 明确格式，outline 大纲层级，numbering 章号，toc 目录，'
                                 'captions 图表题注，references 图表引用，bibliography 参考文献，'
                                 'consistency 格式一致性。有疑问返回空数组。',
                                 dict(instruction=text, scope=kind, candidates=sorted(checks)))
            # Constrain model contributions to the requested structure family.
            if 'captions' in checks and 'references' in intent.checks:
                checks.add('references')
            if 'outline' in checks and 'numbering' in intent.checks:
                checks.add('numbering')
        classify = adviser if kind not in ('headings', 'tables', 'images') and 'outline' in checks else None
        _classify(data, blocks, selected, spec, classify)
        audit['warnings'].extend(w for w in spec['warnings'] if w not in audit['warnings'])
        if kind == 'headings':
            selected &= {b['id'] for b in blocks if b['role_key'] in ('1', '2', '3')}
        if not selected:
            audit['warnings'].append('文档中未找到此范围的可检查对象。')
        audit['selected'] = [b['id'] for b in blocks if b['id'] in selected]
        audit['checked'] = [label for key, label in LABELS.items() if key in checks]

        def emit(block, field, actual, expected, reason, source, severity='red'):
            if block['id'] in selected:
                audit['findings'].append(dict(id=block['id'], field=field, actual=actual, expected=expected,
                    reason=reason, source=source, severity=severity, evidence=block['text'].strip()[:64]))

        if checks & {'outline', 'toc', 'numbering'}:
            _outline(blocks, spec, checks, emit, audit)
        if 'captions' in checks:
            _captions(blocks, checks, spec, emit, audit)
        if 'bibliography' in checks:
            _bibliography(blocks, emit, audit, text)
        if 'format' in checks:
            _format(blocks, spec, selected, emit, audit)
        if 'consistency' in checks:
            _consistency(blocks, selected, emit, audit, text)
        red = sum(r['severity'] == 'red' for r in audit['findings'])
        yellow = len(audit['findings']) - red
        audit['summary'] = f'范围内 {len(selected)} 个内容块，发现 {red} 项明确差异、{yellow} 项需复核。'
        if audit['unsupported'] or audit['warnings']:
            audit['summary'] += '部分要求或对象需另行核对。'
        audit['ok'] = True
    except ValueError as exc:
        audit['errors'].append(str(exc))
        audit['summary'] = str(exc)
    finally:
        if site and adviser:
            adviser.close()
    if adviser:
        audit.update(tokens=adviser.tokens, calls=adviser.calls, provider=adviser.provider, model=adviser.model)
    return audit
