"""Apply reviewed rules to main-story paragraphs and verify the serialized package."""

import re
from collections import Counter
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml.ns import nsmap, qn
from docx.shared import Pt
from lxml import etree

from .perception import PARA_ID, scan


ALIGN = dict(left=WD_ALIGN_PARAGRAPH.LEFT, center=WD_ALIGN_PARAGRAPH.CENTER,
             right=WD_ALIGN_PARAGRAPH.RIGHT, both=WD_ALIGN_PARAGRAPH.JUSTIFY)
RUN_KEYS = ('font', 'size', 'bold')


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


def _assign_styles(doc, rows, roles, styles):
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
        if roles.get(key, -1) < 0:
            continue
        for old, item in zip(rows[key]['runs'], row['runs'], strict=True):
            if old['italic'] != item['italic']:
                item['run'].italic = old['italic']
            if old['vert_align'] != item['vert_align']:
                props = item['run']._r.get_or_add_rPr()
                props.get_or_add_vertAlign().set(qn('w:val'), old['vert_align'])
            item['protected'] = old['protected']
    return current


def _paragraph(p, rule, level):
    props = p._p.get_or_add_pPr()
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
    """Only unmodified single-level decimal definitions have predictable labels here."""
    if not any(rel.reltype == RT.NUMBERING for rel in doc.part.rels.values()):
        return {}
    root = doc.part.numbering_part.element
    definitions = {}
    for abstract in root.xpath('./w:abstractNum[w:multiLevelType/@w:val="singleLevel"]'):
        levels = abstract.xpath('./w:lvl[@w:ilvl="0" and w:numFmt/@w:val="decimal"]', namespaces=nsmap)
        if len(levels) != 1:
            continue
        start = levels[0].xpath('./w:start/@w:val', namespaces=nsmap)
        template = levels[0].xpath('./w:lvlText/@w:val', namespaces=nsmap)
        if start and template and template[0].count('%') == 1 and '%1' in template[0]:
            definitions[abstract.get(qn('w:abstractNumId'))] = int(start[0]), template[0]
    result = {}
    for num in root.xpath('./w:num[not(w:lvlOverride)]'):
        ref = num.xpath('./w:abstractNumId/@w:val')
        if ref and ref[0] in definitions:
            result[int(num.get(qn('w:numId')))] = definitions[ref[0]]
    return result


def _prefixes(doc, rows, roles):
    """Inspect final numbering. Stop trusting counts after content outside scan's scope."""
    lists = _decimal_lists(doc)
    counts = Counter()
    indexed = {row['paragraph']._p: row for row in rows}
    for node in doc.element.body.iter(qn('w:p')):
        row = indexed.get(node)
        if row is None:
            if node.xpath('./w:pPr/w:numPr | ./w:pPr/w:pStyle'):
                break
            continue
        num = row['num_id']
        if num not in lists:
            continue
        start, template = lists[num]
        label = template.replace('%1', str(start + counts[num]))
        counts[num] += 1
        if roles.get(row['id'], -1) <= 0 or row['ilvl'] != 0:
            continue
        if not row['runs'] or row['runs'][0]['protected']:
            continue
        texts = node.xpath('./*[not(self::w:pPr)][1][self::w:r]/*[not(self::w:rPr)][1][self::w:t]')
        if not texts:
            continue
        match = re.match(re.escape(label) + r'[ 　]+(?=\S)', texts[0].text or '')
        if match:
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


def repair(original: bytes, roles: dict[str, int], rules: dict[str, dict], *,
           style_only=False, retry_ids=()) -> bytes:
    doc = Document(BytesIO(original))
    rows = {row['id']: row for row in scan(doc)}
    count = len(doc.styles)
    styles = _styles(doc, roles)
    if not style_only:
        # Resolve the new cascade without direct overrides. Only materialize
        # properties still missing after the shared resolver reads the styles.
        for key, row in rows.items():
            level = roles.get(key, -1)
            if level >= 0:
                _strip_run_properties(row, row, rules.get(str(level), {}))
    current = _assign_styles(doc, rows, roles, styles)
    if not style_only:
        for row in current:
            key = row['id']
            level = roles.get(key, -1)
            if level < 0:
                continue
            rule = rules.get(str(level), {})
            _paragraph(row['paragraph'], rule, level)
            for item in row['runs']:
                _run(item, rule, key in retry_ids)
        for _, text, prefix in _prefixes(doc, current, roles):
            text.text = text.text[len(prefix):]
    return _serialize(original, doc, len(doc.styles) != count)


def _errors(row, level, style, rule, original):
    p = row['paragraph']
    if p.style is None or p.style.style_id != style.style_id:
        yield '段落样式'
    if row['level'] != level or (level and not p._p.xpath('./w:pPr/w:outlineLvl')):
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


def _mask_formatting(row, original, rule):
    """Erase only selected presentation properties for gate 2, keeping all content."""
    props = row['paragraph']._p.pPr
    if props is not None:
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


def verify(original: bytes, output: bytes, roles, rules) -> dict:
    """Re-open both packages. Derive every permitted content delta from the source."""
    source = Document(BytesIO(original))
    target = Document(BytesIO(output))
    before = {row['id']: row for row in scan(source)}
    persisted = {p._p: p._p.get(PARA_ID) for p in target.paragraphs}
    after = {row['id']: row for row in scan(target)}
    styles = _styles(source, roles)
    failures = {}
    for key, level in roles.items():
        if level < 0:
            continue
        if key not in before or key not in after or persisted[after[key]['paragraph']._p] != key:
            failures[key] = ['缺少段落锚点']
            continue
        rule = rules.get(str(level), {})
        errors = list(_errors(after[key], level, styles[level], rule, before[key]))
        if errors:
            failures[key] = errors

    removed = {}
    current = _assign_styles(source, before, roles, styles)
    for key, node, prefix in _prefixes(source, current, roles):
        if key in after and after[key]['text'] == before[key]['text'][len(prefix):]:
            node.text = node.text[len(prefix):]
            removed[key] = prefix
        else:
            failures.setdefault(key, []).append('重复编号')
    for key, level in roles.items():
        if level >= 0 and key in before and key in after:
            rule = rules.get(str(level), {})
            _mask_formatting(before[key], before[key], rule)
            _mask_formatting(after[key], before[key], rule)
    expected = _fingerprints(source, original)
    actual = _fingerprints(target, output)
    expected_counts = _counts(source)
    actual_counts = _counts(target)
    errors = [f'指纹不匹配 {key}' for key in expected if expected[key] != actual[key]]
    errors.extend(f'对象数量变化 {key}' for key in expected_counts
                  if expected_counts[key] != actual_counts[key])
    fingerprint = not errors
    errors.extend(f'{key} 未达标 {"、".join(items)}' for key, items in failures.items())
    return dict(fingerprint=fingerprint, effective=not failures, errors=errors,
                failed_ids=list(failures), removed_prefixes=removed,
                expected_counts=expected_counts, actual_counts=actual_counts,
                expected_hashes=expected, actual_hashes=actual)
