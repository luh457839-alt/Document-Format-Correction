"""Resolve report paragraph formatting and extract document-relative heading features."""

import re
from collections import Counter
from functools import lru_cache
from statistics import median

from docx.enum.style import WD_STYLE_TYPE
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.text.run import Run
from lxml import etree
from sklearn.cluster import Birch


PARA_ID = qn('w14:paraId')
CODE_STYLE = re.compile(r'代码|code(?:block|text|listing)?\b|preformatted|^HTMLPre$', re.I)
EAST_ASIA = re.compile(r'[\u3000-\u9fff\uac00-\ud7af\uff00-\uffef]')
TOC_END = re.compile(r'(?:\t|[.．·…]{2}| {2}|　) *(?:\d{1,4}|[ivxlcdm]{1,8})$', re.I)
TOC_NUMBERED = re.compile(r'.+[^\s\d] \d{1,3}$')
CODE_START = re.compile(
    r'(?:(?:typedef\s+)?(?:struct|union|enum|class)\b(?:\s+\w+)?'
    r'|(?:[\w:*&]+\s+)+\w+\s*\([^;{}]*\))\s*(?=\{|$)'
)
CODE_LITERAL = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|//[^\n]*|/\*.*?\*/''', re.S)


def _flag_code(rows):
    """Mark complete C-like blocks only. An unmatched opener must not hide the report."""
    start = None
    depth = 0
    for index, row in enumerate(rows):
        row['code'] = False
        text = row['text'].strip()
        if depth == 0 and (start is None or not text.startswith('{')):
            start = index if CODE_START.match(text) else None
        if start is None:
            continue
        braces = CODE_LITERAL.sub('', text)
        depth += braces.count('{') - braces.count('}')
        if depth == 0 and '}' in braces:
            for item in rows[start:index + 1]:
                item['code'] = True
            start = None
        elif depth < 0:
            start = None
            depth = 0


def _theme_fonts(doc):
    fonts = {}
    for rel in doc.part.rels.values():
        if rel.reltype != RT.THEME or rel.is_external:
            continue
        theme = etree.fromstring(rel.target_part.blob, etree.XMLParser(resolve_entities=False))
        for family in ('major', 'minor'):
            group = theme.find('.//' + qn('a:' + family + 'Font'))
            if group is None:
                continue
            for script, path in [('latin', qn('a:latin')), ('eastAsia', qn('a:ea')),
                                 ('Hans', qn('a:font') + '[@script="Hans"]')]:
                node = group.find(path)
                if node is not None and node.get('typeface'):
                    fonts[family, script] = node.get('typeface')
    return fonts


def _overlay(values, properties, themes, *, style=False):
    if properties is None:
        return
    for node in properties:
        if not isinstance(node.tag, str):
            continue
        tag = etree.QName(node).localname
        value = node.get(qn('w:val'))
        if tag in ('b', 'i'):
            # Toggle properties invert in styles, but are absolute in direct formatting.
            enabled = value not in ('0', 'false', 'off')
            values[tag] = enabled ^ (style and values.get(tag, False))
        elif tag in ('sz', 'jc', 'outlineLvl', 'vertAlign', 'numId', 'ilvl'):
            if value is not None:
                values[tag] = value
        elif tag == 'numPr':
            _overlay(values, node, themes)
        elif tag == 'rFonts':
            for slot in ('ascii', 'hAnsi', 'eastAsia'):
                name = node.get(qn('w:' + slot))
                theme = node.get(qn('w:' + slot + 'Theme'))
                if theme:
                    family = theme[:5]
                    if slot == 'eastAsia':
                        name = themes.get((family, slot), themes.get((family, 'Hans'), name))
                    else:
                        name = themes.get((family, 'latin'), name)
                if name:
                    values[slot] = name
        elif tag in ('spacing', 'ind') and properties.tag == qn('w:pPr'):
            for attr, raw in node.attrib.items():
                values[etree.QName(attr).localname] = raw


def _style_chain(style):
    seen = set()
    chain = []
    while style is not None and style.style_id not in seen:
        chain.append(style)
        seen.add(style.style_id)
        style = style.base_style
    return chain[::-1]


def _read_run(run, inherited, themes, shallow, char_chain):
    values = inherited.copy()
    if not shallow:
        for properties in char_chain(run._r.style):
            _overlay(values, properties, themes, style=True)
    _overlay(values, run._r.rPr, themes)
    text = run.text
    latin = values.get('ascii') or values.get('hAnsi') or values.get('eastAsia', '')
    east = values.get('eastAsia') or latin
    visible = text.strip()
    east_count = len(EAST_ASIA.findall(visible))
    counts = Counter()
    if east_count:
        counts[east] = east_count
    if len(visible) > east_count:
        counts[latin] += len(visible) - east_count
    protected = (values.get('i', False) or values.get('vertAlign') in ('subscript', 'superscript')
                 or run._r.find('.//' + qn('m:oMath')) is not None
                 or run._r.find(qn('w:drawing')) is not None)
    return dict(run=run, text=text, size=float(values.get('sz', 22)) / 2,
                font=counts.most_common(1)[0][0] if counts else latin,
                fonts=dict(counts), bold=values.get('b', False),
                protected=protected, italic=values.get('i', False),
                vert_align=values.get('vertAlign', 'baseline'))


def _summarize(p, runs, props, level):
    sizes, fonts = Counter(), Counter()
    bold = 0
    for run in runs:
        length = len(run['text'].strip())
        sizes[run['size']] += length
        fonts.update(run['fonts'])
        bold += length * run['bold']
    size = sizes.most_common(1)[0][0]
    line_rule = props.get('lineRule', 'auto')
    line = float(props.get('line', 240)) / (240 if line_rule == 'auto' else 20 * size)
    indent = float(props.get('firstLine', 0)) / 20
    if 'firstLineChars' in props:
        indent = float(props['firstLineChars']) * size / 100
    if 'hanging' in props:
        indent = -float(props['hanging']) / 20
    if 'hangingChars' in props:
        indent = -float(props['hangingChars']) * size / 100
    align = props.get('jc', 'left')
    num_id = int(props.get('numId', 0))
    return dict(paragraph=p, runs=runs, text=p.text, level=level, size=size,
                font=fonts.most_common(1)[0][0], bold=bold / sum(sizes.values()),
                align={'start': 'left', 'end': 'right', 'distribute': 'both'}.get(align, align),
                line=line, line_rule=line_rule, indent=indent,
                before=float(props.get('before', 0)) / 20, after=float(props.get('after', 0)) / 20,
                numbered=num_id > 0, num_id=num_id, ilvl=int(props.get('ilvl', 0)))


def scan(doc, shallow=False):
    """Return editable main-story paragraphs. Only missing/invalid/colliding anchors change."""
    for section in doc.sections:
        cols = section._sectPr.find(qn('w:cols'))
        if cols is not None and (int(cols.get(qn('w:num'), 1)) > 1 or len(cols.findall(qn('w:col'))) > 1):
            raise ValueError('仅支持单栏文档')
    styles = doc.styles
    themes = _theme_fonts(doc)
    defaults = {}
    if not shallow:
        for path in ('./w:docDefaults/w:pPrDefault/w:pPr', './w:docDefaults/w:rPrDefault/w:rPr'):
            for props in styles.element.xpath(path):
                _overlay(defaults, props, themes)

    @lru_cache(None)
    def char_chain(style_id):
        style = styles.get_by_id(style_id, WD_STYLE_TYPE.CHARACTER)
        return [item.element.rPr for item in _style_chain(style)]

    anchors = Counter(node.get(PARA_ID, '').upper() for node in doc.element.iter(qn('w:p')))
    rows = []
    fenced = False
    for p in doc.paragraphs:
        text = p.text.strip()
        if text.startswith(('~~~', '```')):
            fenced = not fenced
            continue
        if fenced or not text:
            continue
        chain = _style_chain(p.style)
        if any(CODE_STYLE.search(style.name or '') for style in chain):
            continue
        values = defaults.copy()
        if not shallow:
            for style in chain:
                _overlay(values, style.element.pPr, themes, style=True)
                _overlay(values, style.element.rPr, themes, style=True)
        _overlay(values, p._p.pPr, themes)
        runs = [_read_run(Run(node, p), values, themes, shallow, char_chain)
                for node in p._p.xpath('./w:r | ./w:hyperlink/w:r')]
        if not any(run['text'].strip() for run in runs):
            continue
        style_name = (chain[-1].name or '') if chain else ''
        match = re.fullmatch(r'(?:heading|标题)\s*([123])', style_name, re.I)
        level = int(match[1]) if match else 0
        if 'outlineLvl' in values:
            outline = int(values['outlineLvl'])
            level = outline + 1 if 0 <= outline < 3 else 0
        row = _summarize(p, runs, values, level)
        row['toc'] = bool(re.fullmatch(r'目\s*录', text) or TOC_END.search(text)
                          or (prefix_level(text) and TOC_NUMBERED.fullmatch(text))
                          or re.fullmatch(r'(?:TOC|目录)\s*(?:\d+|Heading)', style_name, re.I))
        rows.append(row)
        anchors[p._p.get(PARA_ID, '').upper()] -= 1

    _flag_code(rows)
    # Reserve IDs from skipped paragraphs, even when a body paragraph duplicates one.
    seen = {key for key, count in anchors.items() if count > 0}
    next_id = 1
    for row in rows:
        p = row['paragraph']
        key = p._p.get(PARA_ID, '')
        if not re.fullmatch('[0-7][0-9a-fA-F]{7}', key) or key == '00000000' or key.upper() in seen:
            while f'{next_id:08X}' in anchors:
                next_id += 1
            key = f'{next_id:08X}'
            next_id += 1
            p._p.set(PARA_ID, key)
        seen.add(key.upper())
        row['id'] = key
    return rows


def prefix_level(text):
    text = text.strip()
    if match := re.match(r'第[一二三四五六七八九十百零〇两\d]+([章节])', text):
        return 1 if match[1] == '章' else 2
    if re.match(r'[一二三四五六七八九十百]+[、.．]', text):
        return 1
    if re.match(r'[（(][一二三四五六七八九十]+[）)]', text):
        return 2
    if match := re.match(r'(\d{1,3}(?:[.．]\d{1,3}){0,2})(?:[、.．\s]|(?=[\u4e00-\u9fff]))', text):
        return 1 + len(re.findall('[.．]', match[1]))
    return 0


def features(rows):
    """Cluster by formatting alone. Use the largest cluster's median as the body reference."""
    if not rows:
        return rows
    matrix = [[r['size'] / 2, r['bold'] * 2, float(r['align'] == 'center'), r['indent'] / 24,
               r['line'], r['before'] / 12, r['after'] / 12] for r in rows]
    labels = Birch(threshold=.35, n_clusters=None).fit_predict(matrix)
    majority = Counter(labels).most_common(1)[0][0]
    body = [row for row, label in zip(rows, labels) if label == majority]
    base = {k: median(r[k] for r in body) for k in ('size', 'before', 'after', 'indent', 'bold')}
    for row, label in zip(rows, labels):
        text = row['text'].strip()
        prefix = prefix_level(text)
        ratio = row['size'] / base['size']
        center = int(row['align'] == 'center')
        short = len(text) <= 32
        sentence = int(text.endswith(tuple('，。！？：；,;:!?')))
        bold = row['bold']
        row['vector'] = [ratio, bold, (row['indent'] - base['indent']) / base['size'],
                         (row['before'] + 1) / (base['before'] + 1),
                         (row['after'] + 1) / (base['after'] + 1), row['line'], center,
                         int(label != majority), prefix, len(text), sentence, int(row['numbered']),
                         row['level'], bold - base['bold']]
        score = .08 + .25 * bold + .18 * center + min(.34, max(0, ratio - 1))
        if prefix:
            score += .42 if prefix > 1 or text.startswith('第') else .30
        if not short:
            score -= .42
        if sentence:
            score -= .33
        if row['level']:
            score = .98
        row['score'] = max(.01, min(.99, score))
        candidate = row['level'] or prefix or (1 if center or ratio >= 1.3 else 2)
        row['suggested'] = candidate if score >= .30 else 0
    return rows
