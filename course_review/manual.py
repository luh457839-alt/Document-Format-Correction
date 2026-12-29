"""Deterministic all-or-nothing formatting of a saved Word snapshot."""

from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import math
from zipfile import BadZipFile

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.run import Run
from lxml import etree
from pydantic import ValidationError

from .agent import Style
from .operations import _operation
from .package import check_package
from .perception import _style_chain, scan
from .special import (ALIGN, TABLE_ALIGN, TEX, _pictures, _standalone, _table)
from .writer import (_content_snapshot, _field_paragraphs, _fingerprints, _serialize, _prune,
                     repair, verify)


INLINE = {'font', 'size', 'bold', 'italic', 'underline'}
PARAGRAPH = {'role', 'align', 'line', 'indent', 'before', 'after'}
OBJECT = {'table': {'align', 'size', 'font', 'header_bold'}, 'image': {'align', 'max_width_cm'}}
FIELD = './/w:fldChar | .//w:instrText | .//w:fldSimple'
COMPLEX = (FIELD + ' | .//w:ins | .//w:del | .//w:moveTo | .//w:moveFrom | .//w:sdt'
           ' | .//w:object | .//w:sectPr | .//m:oMath | .//m:oMathPara | .//w:pict | .//w:drawing')
DRAWINGS = './w:r/w:drawing | ./w:hyperlink/w:r/w:drawing | ./w:r/w:pict'


def _objects(doc):
    objects = {f'@table:{n}': table for n, table in enumerate(doc.tables, 1)}
    # Keep unsupported drawings in the numbering used by comparison._blocks.
    n = 0
    for p in doc.paragraphs:
        for _ in p._p.xpath(DRAWINGS):
            n += 1
            objects[f'@image:{n}'] = p
    return objects


def _value(field, value):
    if field in ('italic', 'underline', 'header_bold', 'bold'):
        if type(value) is not bool:
            raise ValueError('开关属性需要布尔值')
    elif field == 'role':
        if type(value) is not int or value not in range(4):
            raise ValueError('段落级别只能为 0 至 3')
    elif field == 'max_width_cm':
        if type(value) not in (int, float) or not 0.01 <= value <= 100:
            raise ValueError('图片最大宽度需在 0.01 至 100 厘米之间')
    else:
        try:
            value = getattr(Style.model_validate({field: value}, strict=True), field)
        except ValidationError as exc:
            raise ValueError(f'{field} 的格式值无效') from exc
        if value is None or (isinstance(value, str) and not value.strip()):
            raise ValueError(f'{field} 缺少有效值')
        unit = 240 if field == 'line' else 20
        if field in {'line', 'indent', 'before', 'after'} and not math.isclose(
                value * unit, round(value * unit), abs_tol=1e-7):
            raise ValueError('输入精度超出 Word 可保存范围')
    return value


def _validate(change, rows, objects, blocked):
    if not isinstance(change, dict) or change.keys() - {
            'target', 'field', 'value', 'start', 'end', 'selected_text'}:
        raise ValueError('手动修改的字段不合法')
    key, field = change.get('target'), change.get('field')
    if not isinstance(key, str) or not isinstance(field, str) or 'value' not in change:
        raise ValueError('请指定目标、属性和格式值')
    partial = not change.keys().isdisjoint({'start', 'end', 'selected_text'})
    if key in objects:
        kind = key[1:].split(':')[0]
        if field not in OBJECT[kind] or partial:
            raise ValueError(f'{key} 不支持此操作或文字选区')
        if field == 'align' and change['value'] not in ('left', 'center', 'right'):
            raise ValueError('对象只支持左、中、右对齐')
    else:
        if key not in rows or field not in INLINE | PARAGRAPH:
            raise ValueError('目标或属性不存在，请刷新当前版本')
        row = rows[key]
        p = row['paragraph']._p
        if row['code'] or row['toc'] or p in blocked or p.xpath(COMPLEX):
            raise ValueError('选中段落含域、公式、修订或其他受保护结构，请选择普通段落')
        if field in ('role', 'indent') and row['numbered']:
            raise ValueError('自动列表的层级和缩进受保护')
        if field == 'role' and (p.xpath('./w:hyperlink') or TEX.search(row['text'])):
            raise ValueError('带链接或数学标记的段落不能手动改挂样式')
        if partial:
            start, end = change.get('start'), change.get('end')
            if (field not in INLINE or type(start) is not int or type(end) is not int
                    or not 0 <= start < end <= len(row['text'])):
                raise ValueError('选区无效，段落属性请按整段设置')
            if row['text'][start:end] != change.get('selected_text'):
                raise ValueError('选区文字与保存版本不一致，请重新选择')
    return {**change, 'value': _value(field, change['value'])}


def _distinct(values):
    choices = list(dict.fromkeys(values))
    return choices[0] if len(choices) == 1 else choices


def _read_inline(item, field):
    if field == 'font':
        return list(item['fonts']) or [item['font']]
    if field != 'underline':
        return [item[field]]
    run = item['run']
    if run.underline is not None:
        return [bool(run.underline)]
    for style in reversed(_style_chain(run._parent.style) + _style_chain(run.style)):
        if style.font.underline is not None:
            return [bool(style.font.underline)]
    return [False]


def _inline_value(row, change):
    start, end = change.get('start', 0), change.get('end', len(row['text']))
    offset = 0
    values = []
    for item in row['runs']:
        stop = offset + len(item['text'])
        if item['text'] and offset < end and start < stop:
            values.extend(_read_inline(item, change['field']))
        offset = stop
    return _distinct(values)


def _write_inline(run, field, value):
    if field == 'font':
        run.font.name = value
        fonts = run._r.rPr.rFonts
        fonts.set(qn('w:eastAsia'), value)
        for slot in ('ascii', 'hAnsi', 'eastAsia'):
            fonts.attrib.pop(qn('w:' + slot + 'Theme'), None)
    elif field == 'size':
        run.font.size = Pt(value)
    else:
        setattr(run, field, value)


def _segments(row, edits):
    """Resolve overlapping changes in draft order against the original code points."""
    text = row['text']
    spans = [match.span() for match in TEX.finditer(text)]
    intervals = []
    cuts = {i for span in spans for i in span}
    for index, change in edits:
        start, end = change.get('start', 0), change.get('end', len(text))
        cuts.update((start, end))
        intervals.append((start, end, index, change))
    offset = 0
    for item in row['runs']:
        stop = offset + len(item['text'])
        run = item['run']._r
        protected = (run.getparent() is not row['paragraph']._p or item['vert_align'] != 'baseline'
                     or run.xpath('./*[not(self::w:rPr or self::w:t or self::w:tab)]'))
        edges = [offset, *sorted(x for x in cuts if offset < x < stop), stop]
        for lo, hi in zip(edges, edges[1:]):
            if lo == hi:
                continue
            locked = protected or any(a < hi and lo < b for a, b in spans)
            actions = {}
            for start, end, index, change in intervals:
                if lo < end and start < hi:
                    if locked:
                        if 'start' in change:
                            raise ValueError('文字选区跨越链接、公式、上下标或非普通文本')
                        continue
                    actions[change['field']] = (index, change['value'])
            yield item, lo, hi, actions
        offset = stop
    if offset != len(text):
        raise ValueError('段落文字与可定位的文本片段不一致')


def _unselected(item, actions):
    """Check original metadata on every resulting fragment, including highlights."""
    run = item['run']._r
    if not actions and run.xpath('./*[not(self::w:rPr or self::w:t or self::w:tab)]'):
        return etree.tostring(run, method='c14n', exclusive=True)
    props = deepcopy(run.rPr)
    if props is not None:
        for field, tag in (('size', 'sz'), ('bold', 'b'), ('italic', 'i'), ('underline', 'u')):
            if field in actions:
                for node in props.findall(qn('w:' + tag)):
                    props.remove(node)
        if 'font' in actions and props.rFonts is not None:
            fonts = props.rFonts
            for slot in ('ascii', 'hAnsi', 'eastAsia'):
                fonts.attrib.pop(qn('w:' + slot), None)
                fonts.attrib.pop(qn('w:' + slot + 'Theme'), None)
            _prune(fonts)
    signature = etree.tostring(props, method='c14n', exclusive=True) if props is not None and (
        len(props) or props.attrib) else b''
    return dict(run.attrib), signature


def _span_signature(row, edits):
    return [(lo, hi, _unselected(item, actions)) for item, lo, hi, actions in _segments(row, edits)]


def _write_spans(row, edits):
    touched = set()
    by_run = defaultdict(list)
    for item, lo, hi, actions in _segments(row, edits):
        by_run[item['run']._r].append((lo, hi, actions))
        for index, _ in actions.values():
            touched.add(index)
    if not touched:
        raise ValueError('所选内容均受保护，无法修改')
    for node, pieces in by_run.items():
        if not any(actions for _, _, actions in pieces):
            continue
        for lo, hi, actions in pieces:
            run = Run(node, row['paragraph'])
            if len(pieces) > 1:
                fragment = deepcopy(node)
                run = Run(fragment, row['paragraph'])
                run.text = row['text'][lo:hi]
                node.addprevious(fragment)
            for field, (_, value) in actions.items():
                _write_inline(run, field, value)
        if len(pieces) > 1:
            node.getparent().remove(node)
    return touched


def _object_value(target, key, field):
    if key.startswith('@image:'):
        if not _standalone(target) or not target._p.xpath('./w:r/w:drawing/wp:inline/a:graphic/a:graphicData/pic:pic'):
            raise ValueError('图片需为独立的内嵌图片')
        if field == 'max_width_cm':
            return int(target._p.xpath('./w:r/w:drawing/wp:inline/wp:extent/@cx')[0]) / 360000
        return next((k for k, value in ALIGN.items() if target.alignment == value), 'left')
    if target._tbl.xpath(COMPLEX + ' | .//w:hyperlink | .//w:tbl'):
        raise ValueError('表格含嵌套结构或受保护的内容')
    if field == 'align':
        return next((k for k, value in TABLE_ALIGN.items() if target.alignment == value), 'left')
    values = []
    for i, row in enumerate(target.rows):
        if field == 'header_bold' and i and not row._tr.xpath('./w:trPr/w:tblHeader[not(@w:val="0" or @w:val="false")]'):
            continue
        for node in row._tr.xpath('./w:tc/w:p/w:r[w:t]'):
            run = Run(node, target)
            if not run.text.strip():
                continue
            if field == 'size':
                values.append(run.font.size.pt if run.font.size is not None else None)
            elif field == 'header_bold':
                values.append(run.bold)
            else:
                fonts = node.rPr.rFonts if node.rPr is not None else None
                values.extend(fonts.get(qn('w:' + slot)) if fonts is not None else None
                              for slot in ('ascii', 'hAnsi', 'eastAsia'))
    return _distinct(values)


def _set_object(target, key, change):
    rule = {change['field']: change['value']}
    pending = []
    if key.startswith('@image:'):
        _pictures(target, None, rule, key, pending)
    else:
        _table(target, rule, key, pending)
    if pending:
        raise ValueError('；'.join(pending))


def _read(rows, objects, change):
    key, field = change['target'], change['field']
    if key in objects:
        return _object_value(objects[key], key, field)
    if field in INLINE:
        return _inline_value(rows[key], change)
    return rows[key]['level' if field == 'role' else field]


def _apply(data, changes, audit):
    check_package(data)
    original = Document(BytesIO(data))
    rows = {row['id']: row for row in scan(original)}
    objects = _objects(original)
    blocked = _field_paragraphs(original)
    if not isinstance(changes, list) or not 1 <= len(changes) <= 500:
        raise ValueError('每次请提交 1 至 500 项手动修改')
    edits, plan, roles, spans, last = [], {}, {}, defaultdict(list), {}
    for index, raw in enumerate(changes):
        try:
            change = _validate(raw, rows, objects, blocked)
            key, field = change['target'], change['field']
            before = _read(rows, objects, change)
        except ValueError as exc:
            raise ValueError(f'第 {index + 1} 项：{exc}') from exc
        edits.append(change)
        text = rows[key]['text'] if key in rows else key
        op = _operation(key, field, before, change['value'], text=change.get('selected_text', text),
                        source='手动修改', evidence='保存版本与选区校验', risk='low',
                        signature=audit['input_sha256'], scope=[index, change.get('start'), change.get('end')])
        op.update(status='pending', decision='approve')
        if 'start' in change:
            op.update(start=change['start'], end=change['end'], selected_text=change['selected_text'])
        audit['operations'].append(op)
        if key in rows and field in INLINE:
            spans[key].append((index, change))
            continue
        last[key, field] = index
        if key in objects:
            continue
        item = plan.setdefault(key, dict(kind='body', bind=False, skip=False, preserve=[],
                                         prefix='', dedupe=False, rule={}))
        roles.setdefault(key, rows[key]['level'])
        if field == 'role':
            roles[key] = change['value']
            item.update(kind='heading' if roles[key] else 'body', bind=True)
        else:
            item['rule'][field] = change['value']

    base = data
    if plan:
        base = repair(data, roles, {}, plan=plan)
        result = verify(data, base, roles, {}, plan=plan)
        if not result['effective'] or not result['fingerprint']:
            raise ValueError('段落回读失败：' + '、'.join(result['errors'][:3]))
    doc = Document(BytesIO(base))
    working = {row['id']: row for row in scan(doc)}
    work_objects = _objects(doc)
    baseline = doc.part.blob
    signatures = {}
    active = set(last.values())
    for key, batch in spans.items():
        signatures[key] = _span_signature(working[key], batch)
        active.update(_write_spans(working[key], batch))
    for (key, field), index in last.items():
        if key in work_objects:
            _set_object(work_objects[key], key, edits[index])
    output = base if baseline == doc.part.blob else _serialize(base, doc, False)
    check_package(output)
    audit['gates']['schema'] = True
    actual = Document(BytesIO(output))
    after = {row['id']: row for row in scan(actual)}
    after_objects = _objects(actual)
    old_text, old_objects = _content_snapshot(original)
    new_text, new_objects = _content_snapshot(actual)
    if (list(old_text.values()) != list(new_text.values()) or old_objects != new_objects
            or list(rows) != list(after) or any(row['text'] != after[key]['text'] for key, row in rows.items())
            or any(signatures[key] != _span_signature(after[key], batch) for key, batch in spans.items())
            or _fingerprints(doc, base) != _fingerprints(actual, output)):
        raise ValueError('手动修改未通过内容或结构指纹校验')
    audit['gates']['fingerprint'] = True
    for key, batch in spans.items():
        for item, start, end, actions in _segments(after[key], batch):
            for field, (_, expected) in actions.items():
                if _distinct(_read_inline(item, field)) != expected:
                    raise ValueError(f'{key} 第 {start + 1} 至 {end} 字符的 {field} 属性未生效')
    for index, (op, change) in enumerate(zip(audit['operations'], edits, strict=True)):
        value = _read(after, after_objects, change)
        if index in active and (change['target'] in objects or change['field'] not in INLINE):
            expected = change['value']
            passed = value == expected
            if change['field'] == 'max_width_cm':
                passed = value <= expected + 1 / 360000
            if not passed:
                raise ValueError(f'第 {index + 1} 项 {change["field"]} 未通过属性读回校验')
        status = 'applied' if index in active else 'superseded'
        if index in active and value == op['before']:
            status = 'unchanged'
        op.update(status=status, verified=index in active, actual=value)
    audit['gates']['effective'] = True
    for key, row in rows.items():
        level = after[key]['level']
        selected = [op['field'] for op in audit['operations'] if op['target'] == key]
        audit['rows'].append(dict(id=key, text=row['text'], level=row['level'], role=level,
                                  applied_role=level, kind='heading' if level else 'body',
                                  semantic='标题' if level else '正文', issues=selected,
                                  reason='手动修改' if selected else '保留原文'))
    return output


def apply_manual(data: bytes, changes: list[dict]) -> tuple[dict, bytes | None]:
    """Return a verified snapshot, or a failed audit without any partial document."""
    gates = dict(schema=False, fingerprint=False, effective=False)
    audit = dict(ok=False, status='failed', mode='manual', rows=[], gates=gates, operations=[], errors=[],
                 input_sha256=sha256(data).hexdigest(), output_sha256=None, tokens=0, calls=0)
    try:
        output = _apply(data, changes, audit)
    except (ValueError, BadZipFile, etree.XMLSyntaxError, KeyError, IndexError, TypeError, OverflowError) as exc:
        audit['errors'].append(str(exc))
        for op in audit['operations']:
            op.update(status='failed', verified=False)
        return audit, None
    audit.update(ok=True, status='unchanged' if data == output else 'completed',
                 output_sha256=sha256(output).hexdigest())
    return audit, output
