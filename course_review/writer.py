"""Apply reviewed rules to main-story paragraphs and verify the serialized package."""

import json
import re
from collections import Counter
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import parse_xml
from docx.oxml.ns import nsmap, qn
from docx.shared import Pt
from lxml import etree

from .perception import PARA_ID, _theme_fonts, prefix_level, scan
from .special import (ALIGN, TEX, add_prefix, apply_special, copy_story, effective_properties, enabled,
                      object_values, protect_inline)


RUN_KEYS = ('font', 'size', 'bold')
PARAGRAPH_KEYS = ('align', 'line', 'before', 'after', 'indent')


def _styles(doc, roles):
    result = {}
    for level in sorted(set(roles.values()) - {-1}):
        name = f'Heading {level}' if level else 'Normal'
        if name in doc.styles:
            style = doc.styles[name]
        else:
            style = doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH, builtin=True)
            if level:
                props = style.element.get_or_add_pPr()
                props.get_or_add_outlineLvl().val = level - 1
        result[level] = style
    return result


def _preservation(doc, rows, bindings, targets, plan):
    """Capture omitted effective values before a reviewed style assignment."""
    if not plan:
        return {}
    keys = [key for key in bindings if key in rows and key in targets and 'preserve' in plan[key]]
    if not keys:
        return {}
    themes = _theme_fonts(doc)
    return {key: effective_properties(doc, rows[key]['paragraph'], themes) for key in keys}


def _paragraph_value(props, key):
    if key == 'align':
        return props.get('jc', 'left')
    if key == 'line':
        return (props.get('line', '240'), props.get('lineRule', 'auto'))
    if key == 'indent':
        for name in ('hangingChars', 'hanging', 'firstLineChars', 'firstLine'):
            if name in props:
                return name, props[name]
        return 'firstLine', '0'
    return (props.get(key, '0'), props.get(key + 'Lines'), props.get(key + 'Autospacing', '0'))


def _restore_paragraph(p, key, value):
    props = p._p.get_or_add_pPr()
    if key == 'align':
        props.get_or_add_jc().set(qn('w:val'), value)
    elif key == 'indent':
        name, amount = value
        props.get_or_add_ind().set(qn('w:' + name), amount)
    else:
        spacing = props.get_or_add_spacing()
        names = ('line', 'lineRule') if key == 'line' else (key, key + 'Lines', key + 'Autospacing')
        for name, raw in zip(names, value, strict=True):
            if raw is not None:
                spacing.set(qn('w:' + name), raw)


def _restore_inheritance(doc, rows, preserved, targets):
    themes = _theme_fonts(doc)
    for key, (old_props, old_runs) in preserved.items():
        row = rows[key]
        p = row['paragraph']
        rule = targets[key]
        props, runs = effective_properties(doc, p, themes)
        for name in PARAGRAPH_KEYS:
            old = _paragraph_value(old_props, name)
            if name not in rule and old != _paragraph_value(props, name):
                _restore_paragraph(p, name, old)
        for item, old, new in zip(row['runs'], old_runs, runs, strict=True):
            if not item['text'].strip():
                continue
            run = item['run']
            selected = {} if item['protected'] else rule
            if 'size' not in selected and old['size'] != new['size']:
                run.font.size = Pt(old['size'])
            if 'bold' not in selected and old['bold'] != new['bold']:
                run.bold = old['bold']
            if 'font' not in selected:
                for slot, font in old['font'].items():
                    if font and new['font'].get(slot) != font:
                        fonts = run._r.get_or_add_rPr().get_or_add_rFonts()
                        fonts.set(qn('w:' + slot), font)


def _preservation_errors(old, new, row, rule):
    old_props, old_runs = old
    props, runs = new
    for name in PARAGRAPH_KEYS:
        if name not in rule and _paragraph_value(old_props, name) != _paragraph_value(props, name):
            yield f'未授权的属性变化 {name}'
    if len(old_runs) != len(runs):
        yield '原始文本片段数变化'
        return
    for index, (item, before, after) in enumerate(zip(row['runs'], old_runs, runs), 1):
        if not item['text'].strip():
            continue
        for name in RUN_KEYS:
            if not item['protected'] and name in rule:
                continue
            if name == 'font':
                # Removing an approved manual number may also remove the last
                # Latin glyph. Compare all script slots still in use afterwards.
                changed = any(before[name].get(slot) != value for slot, value in after[name].items())
            else:
                changed = before[name] != after[name]
            if changed:
                yield f'第{index}个文本片段未授权的属性变化 {name}'


def _assign_styles(doc, rows, roles, styles, targets, plan=None):
    preserved = _preservation(doc, rows, roles, targets, plan)
    for key, row in rows.items():
        level = roles.get(key, -1)
        if level < 0:
            continue
        p = row['paragraph']
        if p.style is not None and p.style.style_id == styles[level].style_id:
            continue
        p.style = styles[level]
        if row['numbered']:
            # The new paragraph style may have no connection to the original list.
            num = p._p.get_or_add_pPr().get_or_add_numPr()
            num.get_or_add_numId().val = row['num_id']
            num.get_or_add_ilvl().val = row['ilvl']

    current = scan(doc)
    for row in current:
        key = row['id']
        if key not in targets:
            continue
        if row['numbered'] and not rows[key]['numbered']:
            # A newly assigned Heading may bring its own list. Preserve the
            # original absence of numbering without touching the author's text.
            props = row['paragraph']._p.get_or_add_pPr()
            props.get_or_add_numPr().get_or_add_numId().val = 0
            row.update(numbered=False, num_id=0)
        for old, item in zip(rows[key]['runs'], row['runs'], strict=True):
            if (roles.get(key) == 0 and 0 < rows[key]['bold'] < 1 and 'bold' not in targets[key]
                    and old['bold'] != item['bold']):
                item['run'].bold = old['bold']
            if old['italic'] != item['italic']:
                item['run'].italic = old['italic']
            if old['vert_align'] != item['vert_align']:
                props = item['run']._r.get_or_add_rPr()
                props.get_or_add_vertAlign().set(qn('w:val'), old['vert_align'])
            item['protected'] = old['protected']
    if preserved:
        _restore_inheritance(doc, rows, preserved, targets)
    return current


def _paragraph(p, rule, level):
    if level is None and not rule.keys() & {'align', 'line', 'before', 'after', 'indent'}:
        return
    props = p._p.get_or_add_pPr()
    if level is not None:
        props.get_or_add_outlineLvl().val = level - 1 if level else 9
    fmt = p.paragraph_format
    if 'align' in rule:
        fmt.alignment = ALIGN[rule['align']]
    if 'line' in rule:
        fmt.line_spacing = float(rule['line'])
    for key in ('before', 'after'):
        if key in rule:
            setattr(fmt, 'space_' + key, Pt(rule[key]))
            props.spacing.attrib.pop(qn('w:' + key + 'Lines'), None)
            props.spacing.set(qn('w:' + key + 'Autospacing'), '0')
    if 'indent' in rule:
        fmt.first_line_indent = Pt(rule['indent'])
        for key in ('firstLineChars', 'hangingChars'):
            props.ind.attrib.pop(qn('w:' + key), None)


def _run(item, rule, force):
    if item['protected'] or not item['text'].strip():
        return
    run = item['run']
    if 'font' in rule and (force or set(item['fonts']) != {rule['font']}):
        run.font.name = rule['font']
        fonts = run._r.rPr.rFonts
        fonts.set(qn('w:eastAsia'), rule['font'])
        for slot in ('eastAsia', 'ascii', 'hAnsi'):
            fonts.attrib.pop(qn('w:' + slot + 'Theme'), None)
    if 'size' in rule and (force or item['size'] != rule['size']):
        run.font.size = Pt(rule['size'])
    if 'bold' in rule and (force or item['bold'] != rule['bold']):
        run.bold = rule['bold']


def _decimal_lists(doc):
    """Accept only explicit decimal levels with default restart behavior."""
    if not any(rel.reltype == RT.NUMBERING for rel in doc.part.rels.values()):
        return {}
    root = doc.part.numbering_part.element
    definitions = {}
    for abstract in root.xpath('./w:abstractNum[not(w:numStyleLink or w:styleLink)]'):
        levels = {}
        for node in abstract.findall(qn('w:lvl')):
            depth = int(node.get(qn('w:ilvl')))
            fmt = node.find(qn('w:numFmt'))
            start = node.find(qn('w:start'))
            label = node.find(qn('w:lvlText'))
            if (depth in levels or fmt is None or fmt.get(qn('w:val')) != 'decimal'
                    or start is None or label is None or node.find(qn('w:lvlRestart')) is not None):
                break
            template = label.get(qn('w:val'), '')
            if (not re.fullmatch(r'%[1-9](?:[.．]%[1-9])*[、.．)]?', template)
                    or f'%{depth + 1}' not in template):
                break
            levels[depth] = int(start.get(qn('w:val'))), template
        else:
            if levels:
                definitions[abstract.get(qn('w:abstractNumId'))] = levels
    result = {}
    for num in root.xpath('./w:num[not(w:lvlOverride)]'):
        ref = num.xpath('./w:abstractNumId/@w:val')
        if ref and ref[0] in definitions:
            result[int(num.get(qn('w:numId')))] = definitions[ref[0]]
    return result


def duplicate_prefixes(doc, roles):
    """Find supported manual duplicates without assigning IDs on the caller's document."""
    snapshot = copy_story(doc)
    return {key: prefix for key, _, prefix in _prefixes(snapshot, scan(snapshot), roles)}


def _prefixes(doc, rows, roles, plan=None):
    """Stop trusting the sequence at an unobserved, revised or ambiguous counter."""
    lists = _decimal_lists(doc)
    if not lists or doc.element.xpath('//w:ins | //w:del | //w:moveFrom | //w:moveTo'):
        return
    counters = {num: {} for num in lists}
    indexed = {row['paragraph']._p: row for row in rows}
    for node in doc.element.body.iter(qn('w:p')):
        row = indexed.get(node)
        if row is None:
            break
        num = row['num_id']
        if num not in lists:
            continue
        depth = row['ilvl']
        counts = counters[num]
        # Style-linked multilevel numbering can get its level via w:lvl/w:pStyle,
        # independently of the paragraph's apparent ilvl. Require direct evidence.
        if (depth not in lists[num] or (depth and depth - 1 not in counts)
                or (len(lists[num]) > 1 and not node.xpath('./w:pPr/w:numPr/w:ilvl'))):
            del lists[num]
            continue
        start, template = lists[num][depth]
        for child in list(counts):
            if child > depth:
                del counts[child]
        counts[depth] = counts.get(depth, start - 1) + 1
        key = row['id']
        if roles.get(key, -1) <= 0 or row['runs'][0]['protected']:
            continue
        if plan is not None and (not enabled(plan.get(key)) or plan[key]['kind'] != 'heading'
                                 or not plan[key].get('dedupe', plan[key].get('bind', True))):
            continue
        label = template
        for index, value in counts.items():
            label = label.replace(f'%{index + 1}', str(value))
        if '%' in label:
            continue
        texts = node.xpath('./*[not(self::w:pPr)][1][self::w:r]/*[not(self::w:rPr)][1][self::w:t]')
        if not texts:
            continue
        match = re.match(re.escape(label) + r'[ 　]+(?=\S)', texts[0].text or '')
        if match and not prefix_level(row['text'][match.end():]):
            yield row['id'], texts[0], match[0]


def _serialize(original, doc, styles_changed):
    # Saving through Document.save would also serialize unrelated parts and prune orphans.
    replacements = {str(doc.part.partname).lstrip('/'): doc.part.blob}
    if styles_changed:
        part = doc.part.part_related_by(RT.STYLES)
        replacements[str(part.partname).lstrip('/')] = part.blob
    stream = BytesIO()
    with ZipFile(BytesIO(original)) as source, ZipFile(stream, 'w') as target:
        for info in source.infolist():
            data = replacements.get(info.filename)
            target.writestr(info, source.read(info) if data is None else data)
    return stream.getvalue()


def _approved(plan):
    if plan is None:
        return None
    return {key: dict(item, rule={name: value for name, value in item['rule'].items()
                                 if name not in item.get('preserve', ())})
            for key, item in plan.items()}


def _prepare(doc, rows, roles, rules, plan, style_only=False):
    if plan is None:
        targets = {key: rules.get(str(level), {}) for key, level in roles.items() if level >= 0}
        return rows, roles, targets, {}, []

    # Style assignment and property targets are distinct permissions. A list,
    # caption, title, etc. may receive formatting without changing its style.
    bindings, targets, added, pending = {}, {}, {}, []
    rescan = False
    for key, item in plan.items():
        if not enabled(item):
            continue
        kind = item['kind']
        rule = dict(item['rule'])
        if kind in ('list', 'reference'):
            rule.pop('indent', None)
        row = rows.get(key)
        default_bind = kind == 'heading' or (kind in ('body', 'emphasis') and (rule or (row and row['level'])))
        if kind in ('heading', 'body', 'emphasis') and item.get('bind', default_bind):
            bindings[key] = roles[key]
        if style_only or (not rule and key not in bindings and not item.get('prefix')):
            continue
        targets[key] = rule
        if row is None:
            continue
        if kind == 'formula':
            # Numbered display math uses tab stops and left alignment of the
            # container, checked as one structural operation in apply_special.
            targets[key] = {}
            continue
        prefix = item.get('prefix')
        if prefix and kind == 'heading' and not row['text'].startswith(prefix):
            if add_prefix(row, prefix):
                added[key] = prefix
                rescan = True
            else:
                pending.append(f'{key} 编号已有或结构复杂，保留原文')
        if kind != 'code' and not rule.keys().isdisjoint(RUN_KEYS):
            rescan = protect_inline(row) or rescan
    if rescan:
        rows = {row['id']: row for row in scan(doc)}
        for key, rule in targets.items():
            if key in rows and plan[key]['kind'] != 'code' and not rule.keys().isdisjoint(RUN_KEYS):
                protect_inline(rows[key])
    return rows, bindings, targets, added, pending


_COMPLEX_PARAGRAPH = etree.XPath(
    'boolean(./*[not(self::w:pPr or self::w:r)]'
    ' | ./w:r/*[not(self::w:rPr or self::w:t)]'
    ' | ./w:pPr/*[not(self::w:pStyle or self::w:numPr or self::w:spacing or self::w:ind'
    ' or self::w:jc or self::w:outlineLvl or self::w:rPr)]'
    ' | ./w:pPr/w:numPr/*[not(self::w:numId or self::w:ilvl)]'
    ' | .//w:rPrChange | .//w:rStyle | .//w:vanish | .//w:vertAlign'
    ' | .//*[not(self::w:*)] | .//@r:*)', namespaces=nsmap)


def _field_paragraphs(doc):
    # The field's displayed value may span plain paragraphs between its markers.
    blocked = set()
    depth = 0
    for node in doc.element.body.iter(qn('w:p'), qn('w:fldChar')):
        if node.tag == qn('w:p'):
            if depth:
                blocked.add(node)
        elif node.get(qn('w:fldCharType')) == 'begin':
            depth += 1
        elif node.get(qn('w:fldCharType')) == 'end':
            depth = max(0, depth - 1)
    return blocked


def _independent(row, item, role):
    if not enabled(item) or item.get('prefix') or row['code'] or row['toc']:
        return False
    kind = item['kind']
    if kind == 'heading':
        if role not in (1, 2, 3):
            return False
    elif kind not in ('body', 'emphasis', 'list') or role != 0 or not item['rule']:
        return False
    if row['numbered'] and kind != 'list':
        return False
    return (not TEX.search(row['text']) and not any(run['protected'] for run in row['runs'])
            and not _COMPLEX_PARAGRAPH(row['paragraph']._p))


def _plan_marker(item, role):
    # Bind the fragment to its operation. This processing instruction stays in
    # memory and is never inserted in the document or used as a content gate.
    data = json.dumps([role, item], sort_keys=True, separators=(',', ':')).encode()
    return b'<?review-plan ' + sha256(data).hexdigest().encode() + b'?>'


def freeze_edits(output: bytes, plan: dict, roles: dict) -> dict[str, bytes]:
    """Collect independent paragraphs from a previously verified output only."""
    doc = Document(BytesIO(output))
    plan = _approved(plan)
    blocked = _field_paragraphs(doc)
    fragments = {}
    for row in scan(doc):
        key = row['id']
        node = row['paragraph']._p
        if node in blocked or not _independent(row, plan.get(key), roles.get(key)):
            continue
        marker = _plan_marker(plan[key], roles[key])
        fragments[key] = marker + etree.tostring(node, with_tail=False)
    return fragments


def _list_properties(node):
    return [etree.tostring(child, method='c14n', exclusive=True)
            for child in node.xpath('./w:pPr/w:pStyle | ./w:pPr/w:numPr | ./w:pPr/w:ind')]


def _splice(doc, rows, bindings, targets, roles, plan, reuse, retry_ids):
    blocked = _field_paragraphs(doc)
    candidates = (targets.keys() & reuse.keys()) - set(retry_ids)
    for key in candidates:
        row = rows.get(key)
        if not row or not _independent(row, plan[key], roles.get(key)):
            continue
        original = row['paragraph']._p
        marker = _plan_marker(plan[key], roles[key])
        fragment = reuse[key]
        if original in blocked or not fragment.startswith(marker):
            continue
        try:
            node = parse_xml(fragment[len(marker):])
        except etree.XMLSyntaxError:
            continue
        if node.tag != qn('w:p') or node.get(PARA_ID) != key or _COMPLEX_PARAGRAPH(node):
            continue
        if plan[key]['kind'] == 'list' and _list_properties(node) != _list_properties(original):
            continue
        node.tail = original.tail
        original.getparent().replace(original, node)
        bindings.pop(key, None)
        del targets[key]


def repair(original: bytes, roles: dict[str, int], rules: dict[str, dict], *,
           style_only=False, retry_ids=(), plan=None, reuse: dict[str, bytes] | None = None) -> bytes:
    doc = Document(BytesIO(original))
    plan = _approved(plan)
    rows = {row['id']: row for row in scan(doc)}
    anchored = doc.part.blob if plan is not None else None
    rows, bindings, targets, _, _ = _prepare(doc, rows, roles, rules, plan, style_only)
    count = len(doc.styles)
    styles = _styles(doc, bindings)
    if not style_only:
        if reuse and plan:
            _splice(doc, rows, bindings, targets, roles, plan, reuse, retry_ids)
        # Resolve the new cascade without direct overrides. Only materialize
        # properties still missing after the shared resolver reads the styles.
        for key, row in rows.items():
            if key in targets:
                _strip_run_properties(row, row, targets[key])
    current = _assign_styles(doc, rows, bindings, styles, targets, plan)
    if not style_only:
        for row in current:
            key = row['id']
            if key not in targets:
                continue
            rule = targets[key]
            _paragraph(row['paragraph'], rule, bindings.get(key))
            for item in row['runs']:
                _run(item, rule, key in retry_ids)
        for _, text, prefix in _prefixes(doc, current, roles, plan):
            text.text = text.text[len(prefix):]
        apply_special(doc, rules, plan or {}, _paragraph)
    if anchored is not None and len(doc.styles) == count and anchored == doc.part.blob:
        return original
    return _serialize(original, doc, len(doc.styles) != count)


def _errors(row, level, style, rule, original):
    p = row['paragraph']
    if level is not None and (p.style is None or p.style.style_id != style.style_id):
        yield '段落样式'
    if level is not None and (row['level'] != level or (level and not p._p.xpath('./w:pPr/w:outlineLvl'))):
        yield '大纲级别'
    for key in ('before', 'after', 'indent', 'line', 'align'):
        if key in rule and row[key] != rule[key]:
            yield key
    if 'line' in rule and row['line_rule'] != 'auto':
        yield '行距模式'
    for index, (old, item) in enumerate(zip(original['runs'], row['runs']), 1):
        if old['protected'] or not item['text'].strip():
            continue
        for key in RUN_KEYS:
            if key in rule and (set(item['fonts']) != {rule[key]} if key == 'font' else item[key] != rule[key]):
                yield f'第{index}个文本片段 {key}'


def _mask_formatting(row, original, rule, bound):
    """Erase only selected presentation properties for gate 2, keeping all content."""
    props = row['paragraph']._p.pPr
    if props is not None:
        if bound:
            for child in props.xpath('./w:pStyle | ./w:outlineLvl'):
                props.remove(child)
        if 'align' in rule and props.jc is not None:
            props.remove(props.jc)
        attributes = {'line': ('line', 'lineRule'),
                      'before': ('before', 'beforeLines', 'beforeAutospacing'),
                      'after': ('after', 'afterLines', 'afterAutospacing'),
                      'indent': ('firstLine', 'firstLineChars', 'hanging', 'hangingChars')}
        for key in attributes.keys() & rule.keys():
            node = props.ind if key == 'indent' else props.spacing
            if node is not None:
                for attr in attributes[key]:
                    node.attrib.pop(qn('w:' + attr), None)
                _prune(node)
        _prune(props)
    _strip_run_properties(row, original, rule)


def _strip_run_properties(row, original, rule):
    if rule.keys().isdisjoint(RUN_KEYS):
        return
    for old, item in zip(original['runs'], row['runs']):
        props = item['run']._r.rPr
        if props is None or old['protected'] or not old['text'].strip():
            continue
        if 'size' in rule and props.sz is not None:
            props.remove(props.sz)
        if 'bold' in rule and props.b is not None:
            props.remove(props.b)
        if 'font' in rule and props.rFonts is not None:
            fonts = props.rFonts
            for slot in ('ascii', 'hAnsi', 'eastAsia'):
                fonts.attrib.pop(qn('w:' + slot), None)
                fonts.attrib.pop(qn('w:' + slot + 'Theme'), None)
            _prune(fonts)
        _prune(props)


def _prune(node):
    if not len(node) and not node.attrib and not node.text:
        node.getparent().remove(node)


def _digest(chunks):
    digest = sha256()
    for chunk in chunks:
        digest.update(len(chunk).to_bytes(8, 'big'))
        digest.update(chunk)
    return digest.hexdigest()


def _fingerprints(doc, raw):
    def canonical(node):
        return etree.tostring(node, method='c14n', exclusive=True)

    names = {str(doc.part.partname).lstrip('/'), str(doc.part.part_related_by(RT.STYLES).partname).lstrip('/')}
    with ZipFile(BytesIO(raw)) as package:
        if len(package.namelist()) != len(set(package.namelist())):
            raise ValueError('DOCX 内含同名部件')
        parts = {key: sha256(package.read(key)).digest() for key in sorted(package.namelist())
                 if key not in names}
    return {
        'text': _digest(s.encode() for s in doc.element.xpath('//w:t/text()')),
        'math': _digest(canonical(node) for node in doc.element.xpath('//m:oMath')),
        'media': _digest(value for key, value in parts.items() if key.startswith('word/media/')),
        'parts': _digest(key.encode() + digest for key, digest in parts.items()),
        'styles': sha256(canonical(doc.styles.element)).hexdigest(),
        'document': sha256(canonical(doc.element)).hexdigest(),
    }


def _counts(doc):
    """Count references in the main story, including repeated uses of one image."""
    tags = Counter(node.tag for node in doc.element.iter())
    return dict(math=tags[qn('m:oMath')], charts=tags[qn('c:chart')],
                images=tags[qn('a:blip')] + tags['{urn:schemas-microsoft-com:vml}imagedata'])


def _content_snapshot(doc):
    # Keep original per-paragraph text independently of the formatting code.
    # A caption may move and a LaTeX run may split. Neither can lose text.
    texts = {p: ''.join(t.text or '' for t in p.iter(qn('w:t')))
             for p in doc.element.iter(qn('w:p'))}
    objects = doc.element.xpath('//m:oMath | //a:blip | //c:chart | //w:instrText')
    protected = sorted(etree.tostring(node, method='c14n', exclusive=True) for node in objects)
    return texts, _digest(protected)


def verify(original: bytes, output: bytes, roles, rules, *, plan=None) -> dict:
    """Re-open both packages. Derive every permitted content delta from the source."""
    source = Document(BytesIO(original))
    plan = _approved(plan)
    target = Document(BytesIO(output))
    rows = {row['id']: row for row in scan(source)}
    source_text, source_objects = _content_snapshot(source)
    target_text, target_objects = _content_snapshot(target)
    before, bindings, targets, added, pending = _prepare(source, rows, roles, rules, plan)
    persisted = {p._p: p._p.get(PARA_ID) for p in target.paragraphs}
    after = {row['id']: row for row in scan(target)}
    original_values = _preservation(source, before, bindings, targets, plan)
    output_values = _preservation(target, after, bindings, targets, plan)
    styles = _styles(source, bindings)
    failures = {}
    changes = [f'{key} 补入编号 {prefix.strip()}' for key, prefix in added.items()]
    for key, rule in targets.items():
        if key not in before or key not in after or (
                output != original and persisted[after[key]['paragraph']._p] != key):
            failures[key] = ['缺少段落锚点']
            continue
        level = bindings.get(key)
        errors = list(_errors(after[key], level, styles.get(level), rule, before[key]))
        if key in original_values:
            errors.extend(_preservation_errors(original_values[key], output_values[key], before[key], rule))
        if errors:
            failures[key] = errors
        elif (level is None and rule and before[key]['paragraph']._p.xml != after[key]['paragraph']._p.xml):
            changes.append(f'{key} 调整专用段落格式')

    removed = {}
    current = _assign_styles(source, before, bindings, styles, targets, plan)
    for key, node, prefix in _prefixes(source, current, roles, plan):
        if key in after and after[key]['text'] == before[key]['text'][len(prefix):]:
            node.text = node.text[len(prefix):]
            removed[key] = prefix
        else:
            failures.setdefault(key, []).append('重复编号')
    # Special objects have no blanket property exemptions. Compare their full
    # source-derived XML including positions, number tabs and picture geometry.
    special, unresolved = apply_special(source, rules, plan or {}, _paragraph)
    changes.extend(special)
    pending.extend(unresolved)
    for key, rule in targets.items():
        if key in before and key in after:
            _mask_formatting(before[key], before[key], rule, key in bindings)
            _mask_formatting(after[key], before[key], rule, key in bindings)
    expected = _fingerprints(source, original)
    actual = _fingerprints(target, output)
    expected_counts = _counts(source)
    actual_counts = _counts(target)
    errors = [f'指纹不匹配 {key}' for key in expected if expected[key] != actual[key]]
    for key, prefix in added.items():
        node = before[key]['paragraph']._p
        source_text[node] = prefix + source_text[node]
    for key, prefix in removed.items():
        node = before[key]['paragraph']._p
        source_text[node] = source_text[node].removeprefix(prefix)
    if Counter(source_text.values()) != Counter(target_text.values()):
        errors.append('原始段落文本与批准的编号变更不符')
    if source_objects != target_objects:
        errors.append('原始公式、图表、图片引用或域指令变化')
    errors.extend(f'对象数量变化 {key}' for key in expected_counts
                  if expected_counts[key] != actual_counts[key])
    fingerprint = not errors
    if not fingerprint:
        changes = []
    errors.extend(f'{key} 未达标 {"、".join(items)}' for key, items in failures.items())
    return dict(fingerprint=fingerprint, effective=not failures and fingerprint, errors=errors,
                failed_ids=list(failures), removed_prefixes=removed,
                special_changes=changes, special_pending=pending, added_prefixes=added,
                expected_counts=expected_counts, actual_counts=actual_counts,
                expected_hashes=expected, actual_hashes=actual)
