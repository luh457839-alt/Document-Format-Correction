"""Read-only main-story comparison for Word report snapshots."""

from base64 import b64encode
from bisect import bisect_left
from collections import Counter, defaultdict, deque
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import re

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.text.run import Run

from .perception import (CODE_STYLE, EAST_ASIA, PARA_ID, _read_run, _style_chain, _summarize,
                         _theme_fonts, scan)
from .package import check_package
from .manual import COMPLEX, DRAWINGS
from .special import (PREFIX, TABLE_ALIGN, TEX, _equation_values, _width, caption_position,
                      effective_properties)
from .writer import _decimal_lists, _field_paragraphs


RUN_FIELDS = ('font', 'size', 'bold', 'italic', 'vertical', 'color', 'underline', 'highlight', 'shading')
PARAGRAPH_FIELDS = ('align', 'indent', 'before', 'after', 'line', 'line_rule', 'style',
                    'position', 'number_align', 'header_bold', 'fit_page', 'shading')
IMAGE_TYPES = {'image/png': b'\x89PNG\r\n\x1a\n', 'image/jpeg': b'\xff\xd8\xff', 'image/gif': b'GIF8'}


def _automatic_number(row, definitions, counters):
    number, depth = row.get('num_id', 0), row.get('ilvl', 0)
    if not number:
        return ''
    if depth not in definitions.get(number, {}):
        name = row.get('style', '')
        return '•' if name.lower().startswith('list bullet') else ''
    start, label = definitions[number][depth]
    counts = counters[number]
    for child in list(counts):
        if child > depth:
            del counts[child]
    counts[depth] = counts.get(depth, start - 1) + 1
    for layer, value in counts.items():
        label = label.replace(f'%{layer + 1}', str(value))
    return label if '%' not in label else ''


def _image(doc, drawing, available, preview_budget):
    result = dict(src='', width_cm=None, height_cm=None, alt='')
    extent = list(drawing.iter(qn('wp:extent')))
    if extent:
        for axis, key in [('cx', 'width_cm'), ('cy', 'height_cm')]:
            raw = extent[0].get(axis, '')
            if raw.isdecimal() and len(raw) < 15:
                result[key] = round(int(raw) / 360000, 4)
        if available and result['width_cm']:
            result['fit_page'] = result['width_cm'] <= available / 360000
    description = next(drawing.iter(qn('wp:docPr')), None)
    if description is not None:
        result['alt'] = description.get('descr', '')
    embeds = [node.get(qn('r:embed')) for node in drawing.iter(qn('a:blip'))]
    if not embeds or not embeds[0]:
        return result
    rel = doc.part.rels.get(embeds[0])
    if not rel or rel.is_external:
        return result
    part = rel.target_part
    raw = part.blob
    result['digest'] = sha256(raw).hexdigest()
    mime = part.content_type.lower()
    if (mime in IMAGE_TYPES and raw.startswith(IMAGE_TYPES[mime])
            and len(raw) <= min(4 * 1024**2, preview_budget[0])):
        result['src'] = f'data:{mime};base64,' + b64encode(raw).decode('ascii')
        preview_budget[0] -= len(raw)
    return result


def _overlay_decoration(values, properties, paragraph=False):
    if properties is None:
        return
    for tag, field, attr in [('shd', 'shading', 'fill'), ('highlight', 'highlight', 'val'),
                             ('u', 'underline', 'val'), ('color', 'color', 'val')]:
        if paragraph and tag != 'shd':
            continue
        element = properties.find(qn('w:' + tag))
        if element is None:
            continue
        value = element.get(qn('w:' + attr), '')
        if field in ('color', 'shading'):
            value = value.upper() if re.fullmatch('[a-fA-F0-9]{6}', value) else None
        elif field == 'underline':
            value = value not in ('none', '0', 'false', 'off')
        elif not re.fullmatch('[A-Za-z]{1,20}', value) or value == 'none':
            value = None
        values[field] = value


def _decorations(doc, chain):
    defaults = dict(color=None, shading=None, underline=False, highlight=None)
    for props in doc.styles.element.xpath('./w:docDefaults/w:rPrDefault/w:rPr'):
        _overlay_decoration(defaults, props)
    pdefaults = {'shading': None}
    for props in doc.styles.element.xpath('./w:docDefaults/w:pPrDefault/w:pPr'):
        _overlay_decoration(pdefaults, props, True)

    @lru_cache(None)
    def inherited(style_id):
        run_values, paragraph = defaults.copy(), pdefaults.copy()
        for style in _style_chain(doc.styles.get_by_id(style_id, WD_STYLE_TYPE.PARAGRAPH)):
            _overlay_decoration(run_values, style.element.rPr)
            _overlay_decoration(paragraph, style.element.pPr, True)
        return run_values, paragraph

    def resolve(p, node=None):
        run, paragraph = inherited(p._p.style)
        if node is None:
            values = paragraph.copy()
            _overlay_decoration(values, p._p.pPr, True)
        else:
            values = run.copy()
            for props in chain(node.style):
                _overlay_decoration(values, props)
            _overlay_decoration(values, node.rPr)
        return values

    return resolve


def _run(item):
    return dict(text=item['text'], font=item['font'], size=item['size'], bold=item['bold'],
                italic=item['italic'], vertical=item['vert_align'], fonts=list(item['fonts']))


def _math_runs(p, row, decorations):
    # Preserve inline equation order. OMML is displayed as its token text, never raw XML.
    result = []
    by_element = {item['run']._r: _run(item) for item in row['runs']}
    for node in p._p.xpath('./w:r | ./w:hyperlink/w:r | ./m:oMath | ./m:oMathPara'):
        if node in by_element:
            item = by_element[node]
            if item['text']:
                item.update(decorations(p, node), selectable=False)
                item['link'] = node.getparent().tag == qn('w:hyperlink')
                item['plain'] = not node.xpath('./*[not(self::w:rPr or self::w:t or self::w:tab)]')
                result.append(item)
        elif node.tag in (qn('m:oMath'), qn('m:oMathPara')):
            value = ''.join(item.text or '' for item in node.iter(qn('m:t'))) or '〔公式〕'
            result.append(dict(text=value, font='Cambria Math', fonts=['Cambria Math'], size=row['size'],
                               bold=False, italic=False, vertical='baseline', math=True, selectable=False,
                               color=None, shading=None, highlight=None, underline=False))
    return result


def _selection(block, p, row, fields):
    spans = []
    blocked = p._p in fields or bool(p._p.xpath(COMPLEX))
    allowed = bool(block['kind'] == 'paragraph' and row.get('id') and not row['toc'] and not blocked)
    protected = iter(TEX.finditer(block['text']))
    formula = next(protected, None)
    offset = 0
    for run in block['runs']:
        end = offset + len(run['text'])
        run.update(start=offset, end=end)
        if allowed and run.get('plain') and not run.get('link') and run['vertical'] == 'baseline':
            run['selectable'] = True
            while offset < end:
                while formula and formula.end() <= offset:
                    formula = next(protected, None)
                if formula and formula.start() <= offset:
                    run['selectable'] = False
                    offset = min(end, formula.end())
                    continue
                stop = min(end, formula.start()) if formula else end
                if spans and spans[-1]['end'] == offset:
                    spans[-1]['end'] = stop
                else:
                    spans.append(dict(start=offset, end=stop))
                offset = stop
        offset = end
    block.update(selectable=bool(spans), editable=allowed, spans=spans, toc=row.get('toc', False),
                 automatic=bool(row.get('numbered')), list_level=row.get('ilvl', 0))


def _fallback(p, props, themes, chain):
    # Tables, styled code and drawings are intentionally outside scan's writable scope.
    runs = [_read_run(Run(node, p), props, themes, False, chain)
            for node in p._p.xpath('./w:r | ./w:hyperlink/w:r')]
    if any(item['text'].strip() for item in runs):
        return _summarize(p, runs, props, 0)
    return dict(runs=[], level=0, size=float(props.get('sz', 22)) / 2,
                font=props.get('eastAsia', props.get('ascii', '')), bold=props.get('b', False),
                align=props.get('jc', 'left'), indent=float(props.get('firstLine', 0)) / 20,
                before=float(props.get('before', 0)) / 20, after=float(props.get('after', 0)) / 20,
                line=float(props.get('line', 240)) / 240, line_rule=props.get('lineRule', 'auto'))


def _base(kind, row):
    block = {key: row[key] for key in ('size', 'font', 'level', 'align', 'indent', 'before',
                                       'after', 'line', 'line_rule')}
    block.update(kind=kind, text='', bold=row['bold'] >= .5, runs=[], number='')
    return block


def _table(doc, obj, themes, chain, decorations):
    cells, cell_runs, runs, header = [], [], [], []
    layout, header_rows, vertically_merged = [], [], {}
    widths = obj._tbl.xpath('./w:tblGrid/w:gridCol/@w:w')
    widths = [int(w) for w in widths] if all(re.fullmatch(r'[0-9]{1,9}', w) for w in widths) else []
    align = next((k for k, v in TABLE_ALIGN.items() if v == obj.alignment), 'left')
    for index, tr in enumerate(obj._tbl.xpath('./w:tr')):
        texts, formats, positions = [], [], []
        column = 0
        first = not index or tr.xpath('./w:trPr/w:tblHeader[not(@w:val="0" or @w:val="false")]')
        if first:
            header_rows.append(index)
        for cell in tr.xpath('./w:tc'):
            info = dict(paragraphs=[], columns=cell.grid_span, rows=1, shading=None)
            _overlay_decoration(info, cell.tcPr, True)
            if cell.vMerge == 'continue' and column in vertically_merged:
                vertically_merged[column]['rows'] += 1
                info['rows'] = 0
            elif cell.vMerge == 'restart':
                vertically_merged[column] = info
            else:
                vertically_merged.pop(column, None)
            column += cell.grid_span
            positions.append(info)
            paragraphs, items = [], []
            for node in cell.xpath('./w:p'):
                p = Paragraph(node, obj)
                props, _ = effective_properties(doc, p, themes)
                row = _fallback(p, props, themes, chain)
                parts = _math_runs(p, row, decorations)
                info['paragraphs'].append(dict(align=row['align'], start=len(items), count=len(parts)))
                paragraphs.append(''.join(run['text'] for run in parts))
                items.extend(parts)
            if cell.xpath('./w:tbl'):
                paragraphs.append('〔嵌套表格〕')
            texts.append('\n'.join(paragraphs))
            formats.append(items)
            if first:
                header.extend(item['bold'] for item in items)
            runs.extend(items)
        cells.append(texts)
        cell_runs.append(formats)
        layout.append(positions)
    block = dict(kind='table', text='\n'.join('\t'.join(row) for row in cells), cells=cells,
                 cell_layout=layout, column_widths=widths, header_rows=header_rows,
                 cell_runs=cell_runs, runs=runs, number='', header_bold=bool(header) and all(header),
                 level=0, indent=0, before=0, after=0, line=1, line_rule='auto', align=align)
    for field, default in [('font', ''), ('size', 11), ('bold', False)]:
        values = Counter(item[field] for item in runs if item[field] is not None)
        block[field] = values.most_common(1)[0][0] if values else default
    return block


def _blocks(raw, *, previews=True):
    check_package(raw, validate=False)
    doc = Document(BytesIO(raw))
    persisted = {p._p for p in doc.paragraphs if p._p.get(PARA_ID)}
    rows = {r['paragraph']._p: r for r in scan(doc)}
    fields = _field_paragraphs(doc)
    themes = _theme_fonts(doc)
    try:
        definitions = _decimal_lists(doc)
    except (ValueError, TypeError):
        definitions = {}
    counters = defaultdict(dict)
    sections = list(doc.sections) or [None]
    section_index = 0
    paragraph_index = 0
    budget = [10 * 1024**2 if previews else 0]
    fenced = False
    blocks = []
    counts = Counter()

    @lru_cache(None)
    def chain(style_id):
        style = doc.styles.get_by_id(style_id, WD_STYLE_TYPE.CHARACTER)
        return [item.element.rPr for item in _style_chain(style)]

    identifiers = set()

    def append(block, p=None):
        kind = block['kind']
        counts[kind] += 1
        anchor = p._p.get(PARA_ID) if p is not None else None
        if anchor and (not re.fullmatch(r'[0-7][0-9a-fA-F]{7}', anchor) or anchor.upper() in identifiers):
            anchor = None
        if anchor:
            identifiers.add(anchor.upper())
        block.setdefault('shading', None)
        block.setdefault('spans', [])
        block.setdefault('selectable', False)
        block.update(index=len(blocks) + 1, anchor=anchor, native=bool(anchor and p._p in persisted),
                     identifier=anchor or f'@{kind}:{counts[kind]}')
        blocks.append(block)

    decorations = _decorations(doc, chain)
    for p in doc.iter_inner_content():
        if isinstance(p, Table):
            append(_table(doc, p, themes, chain, decorations))
            continue
        paragraph_index += 1
        section = sections[section_index]
        if p._p.xpath('./w:pPr/w:sectPr') and section_index + 1 < len(sections):
            section_index += 1
        row = rows.get(p._p)
        props = None
        if row is None:
            props, _ = effective_properties(doc, p, themes)
            row = _fallback(p, props, themes, chain)
        style = getattr(p.style, 'name', '') or ''
        fence = p.text.strip().startswith(('~~~', chr(96) * 3))
        code = fenced or fence or row.get('code') or any(
            CODE_STYLE.search(s.name or '') for s in _style_chain(p.style))
        if fence:
            fenced = not fenced
        equation = dict(count=0, align=[], number_align=[])
        if not code:
            _equation_values(p, equation, props or {'jc': row['align']})
        kind = 'code' if code else 'formula' if equation['count'] else 'paragraph'
        block = _base(kind, row)
        block['paragraph_index'] = paragraph_index
        block['style'] = style
        block['runs'] = _math_runs(p, row, decorations)
        block.update(decorations(p))
        block['text'] = ''.join(item['text'] for item in block['runs'])
        block['number'] = _automatic_number(dict(row, style=style), definitions, counters)
        block['outline'] = bool(p._p.xpath('./w:pPr/w:outlineLvl'))
        if equation['count']:
            block['align'] = equation['align'][0]
            block['number_align'] = next(iter(equation['number_align']), None)
        caption = re.match(r'^(图|表|Figure|Fig\.?|Table)\s*\d', p.text.strip(), re.I)
        if caption:
            label = 'table_caption' if caption[1].lower() in ('表', 'table') else 'caption'
            block['position'] = caption_position(p, label)
        drawings = p._p.xpath(DRAWINGS)
        if block['text'] or not drawings:
            _selection(block, p, row, fields)
            append(block, p)
        for drawing in drawings:
            image = _base('image', row)
            image['paragraph_index'] = paragraph_index
            image.update(_image(doc, drawing, _width(section, p), budget))
            append(image)
    return blocks


def _identity(block):
    return block['kind'], block.get('digest') or block['text']


def _match(left, right):
    """Return the left index for each matched right block, without consuming a block twice."""
    matches = {}
    taken = set()
    by_anchor = {b['anchor']: i for i, b in enumerate(left) if b['anchor']}
    for j, block in enumerate(right):
        i = by_anchor.get(block['anchor'])
        if i is None or i in taken:
            continue
        original = left[i]
        # If neither file persisted the ID, scan generated two unrelated position IDs.
        numbered_edit = (len(left) == len(right) and i == j
                         and PREFIX.sub('', original['text'], count=1) == PREFIX.sub('', block['text'], count=1))
        if original['native'] or block['native'] or numbered_edit:
            matches[j] = i
            taken.add(i)
    remaining = defaultdict(deque)
    for i, block in enumerate(left):
        if i not in taken:
            remaining[_identity(block)].append(i)
    for j, block in enumerate(right):
        queue = remaining[_identity(block)]
        if j not in matches and queue:
            matches[j] = queue.popleft()
            taken.add(matches[j])
    # Pair edits in the same unmatched gap, including manual number changes.
    gaps = defaultdict(deque)
    boundaries = set(matches.values())
    prior = None
    for i, block in enumerate(left):
        if i in boundaries:
            prior = i
        else:
            gaps[prior, block['kind']].append(i)
    prior = None
    for j, block in enumerate(right):
        if j in matches:
            prior = matches[j]
        elif gaps[prior, block['kind']]:
            matches[j] = gaps[prior, block['kind']].popleft()
    return matches


def _moves(left, right, matches):
    # Compare relative order, excluding insertions and deletions. A caption crossing
    # an object is the moved entity even when either side could explain the swap.
    tails, last, previous = [], [], {}
    for j in sorted(matches):
        i = matches[j]
        if left[i].get('position') != right[j].get('position') and i != j:
            continue
        index = bisect_left(tails, i)
        previous[j] = last[index - 1] if index else None
        if index == len(tails):
            tails.append(i)
            last.append(j)
        else:
            tails[index] = i
            last[index] = j
    stable = set()
    cursor = last[-1] if last else None
    while cursor is not None:
        stable.add(cursor)
        cursor = previous[cursor]
    return set(matches) - stable


def _spans(block, field, skip=0):
    # Merge adjacent identical properties so run splitting alone is invisible.
    spans = []
    for run in block['runs']:
        text = run['text'].replace('\t', '') if block['kind'] == 'formula' else run['text']
        if skip:
            skip, text = max(0, skip - len(text)), text[skip:]
        if not text.strip():
            continue
        value = run[field]
        if field == 'font' and len(run.get('fonts', [])) > 1:
            east, latin = run['fonts'][:2]
            value = east if not EAST_ASIA.sub('', text.strip()) else latin
            if EAST_ASIA.search(text) and value != east:
                value = run['fonts']
        if spans and spans[-1][1] == value:
            spans[-1][0] += len(text)
        else:
            spans.append([len(text), value])
    return spans


def _changes(before, after):
    if before is None or after is None:
        return [dict(field='text', before=before and before['text'], after=after and after['text'])]
    changes = []

    def add(field, old, new):
        if old != new:
            changes.append(dict(field=field, before=old, after=new))

    old, new = before['text'], after['text']
    if after['kind'] == before['kind'] == 'formula':
        old, new = old.replace('\t', ''), new.replace('\t', '')
    left_prefix = right_prefix = 0
    if old != new:
        if before['number'] and old.startswith(before['number']) and old[len(before['number']):].lstrip() == new:
            add('dedupe', before['number'], '')
            left_prefix = len(old) - len(new)
        elif PREFIX.sub('', old, count=1) == PREFIX.sub('', new, count=1):
            original, revised = PREFIX.match(old), PREFIX.match(new)
            add('numbering', original[0] if original else '', revised[0] if revised else '')
            left_prefix = original.end() if original else 0
            right_prefix = revised.end() if revised else 0
        else:
            add('text', old, new)
    add('numbering', before['number'], after['number'])
    add('role', before['level'], after['level'])
    if before['level'] == after['level'] and before.get('outline') != after.get('outline'):
        level = before['level']
        add('role', level if before.get('outline') else None, level if after.get('outline') else None)
    for field in PARAGRAPH_FIELDS:
        add(field, before.get(field), after.get(field))
    if after['kind'] == 'image':
        add('max_width_cm', before.get('width_cm'), after['width_cm'])
        add('height_cm', before.get('height_cm'), after['height_cm'])
        add('image', before.get('digest'), after.get('digest'))
    for field in RUN_FIELDS:
        a, b = _spans(before, field, left_prefix), _spans(after, field, right_prefix)
        if a == b:
            continue
        old_values, new_values = [v for _, v in a], [v for _, v in b]
        if old_values != new_values:
            add(field, old_values[0] if len(a) == 1 else old_values, new_values[0] if len(b) == 1 else new_values)
        elif old == new:
            add(field, a, b)
    return changes


def compare(before: bytes, after: bytes) -> list[dict]:
    """Return aligned, JSON-serializable main-story blocks, in the result's order."""
    left = _blocks(before)
    right = [block.copy() for block in left] if before == after else _blocks(after)
    matches = _match(left, right)
    moved = _moves(left, right, matches)
    reverse = {i: j for j, i in matches.items()}
    deletions = defaultdict(list)
    following = len(right)
    for i in reversed(range(len(left))):
        if i in reverse:
            following = reverse[i]
        else:
            deletions[following].append(i)
    rows, used = [], set()

    def emit(a, b, move=False):
        block = a or b
        before_id = a and a['identifier']
        after_id = b and b['identifier']
        identifier = block['identifier']
        if identifier in used or (not a and identifier in reserved):
            identifier = f'added:{identifier}:{block["index"]}'
        used.add(identifier)
        target = identifier if block['kind'] == 'paragraph' else '@' + block['kind']
        changes = _changes(a, b)
        for side in (a, b):
            if side:
                for key in ('native', 'identifier', 'anchor'):
                    side.pop(key)
        rows.append(dict(id=identifier, before_id=before_id, after_id=after_id, target=target,
                         before=a, after=b, changes=changes, moved=move))

    reserved = {b['identifier'] for b in left}
    for j, block in enumerate(right):
        for i in reversed(deletions[j]):
            emit(left[i], None)
        emit(left[matches[j]] if j in matches else None, block, j in moved)
    for i in reversed(deletions[len(right)]):
        emit(left[i], None)
    return rows
