"""Constrained operations on text spans, tables, pictures and display equations."""

import re
from copy import deepcopy

from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, Twips
from docx.shape import InlineShape
from docx.text.paragraph import Paragraph

from .perception import CODE_STYLE, PARA_ID, _style_chain, prefix_level


ALIGN = dict(left=WD_ALIGN_PARAGRAPH.LEFT, center=WD_ALIGN_PARAGRAPH.CENTER,
             right=WD_ALIGN_PARAGRAPH.RIGHT, both=WD_ALIGN_PARAGRAPH.JUSTIFY)
TABLE_ALIGN = dict(left=WD_TABLE_ALIGNMENT.LEFT, center=WD_TABLE_ALIGNMENT.CENTER,
                   right=WD_TABLE_ALIGNMENT.RIGHT)
TEX = re.compile(r'(?<!\\)\$\$.+?(?<!\\)\$\$|(?<!\\)\$[^$\n]+?(?<!\\)\$'
                 r'|\\\(.+?\\\)|\\\[.+?\\\]', re.S)
PREFIX = re.compile(r'(?:\d{1,3}(?:[.．]\d{1,3}){0,2}[.．、]?|第[一二三四五六七八九十百零〇两\d]+[章节]'
                    r'|[一二三四五六七八九十百]+[、.．]|[（(][一二三四五六七八九十百\d]+[）)])[ 　]+')
NUMBER = re.compile(r'[（(]\s*\d+(?:[-.．–]\d+)*\s*[）)]')
COMPLEX = ('.//w:bookmarkStart | .//w:bookmarkEnd | .//w:commentRangeStart | .//w:commentRangeEnd'
           ' | .//w:fldSimple | .//w:fldChar | .//w:instrText | .//w:hyperlink | .//w:ins | .//w:del'
           ' | .//w:sdt | .//w:sectPr | .//w:br | .//w:pageBreakBefore | .//wp:anchor')


def enabled(item):
    return bool(item) and not item.get('skip') and item.get('kind') != 'skip'


def add_prefix(row, prefix):
    """Only prepend a validated number to an ordinary leading text node."""
    if row['text'].startswith(prefix):
        return False
    node = row['paragraph']._p
    if (not PREFIX.fullmatch(prefix) or row['numbered'] or prefix_level(row['text'])
            or row['runs'][0]['protected'] or node.xpath(COMPLEX + ' | .//m:oMath | .//w:drawing')):
        return False
    texts = node.xpath('./*[not(self::w:pPr)][1][self::w:r]/*[not(self::w:rPr)][1][self::w:t]')
    if not texts or not (texts[0].text or '').strip():
        return False
    texts[0].text = prefix + texts[0].text
    return True


def protect_inline(row):
    """Keep LaTeX spanning multiple runs, hyperlinks and field content opaque.

    Only split plain runs with one text leaf. Each piece keeps the original run
    properties. Repeating this operation at an existing boundary has no effect.
    """
    p = row['paragraph']
    spans = [m.span() for m in TEX.finditer(p.text)]
    field = bool(p._p.xpath('.//w:fldChar | .//w:instrText'))
    offset = 0
    split = False
    for item in row['runs']:
        text = item['run'].text
        end = offset + len(text)
        run = item['run']._r
        if field or run.getparent() is not p._p:
            item['protected'] = True
        elif not item['protected'] and any(a < end and b > offset for a, b in spans):
            item['protected'] = True
            cuts = sorted({x - offset for span in spans for x in span if offset < x < end})
            if cuts and len(run.xpath('./w:t')) == 1 and not run.xpath('./*[not(self::w:rPr or self::w:t)]'):
                for start, stop in zip([0] + cuts, cuts + [len(text)]):
                    piece = deepcopy(run)
                    leaf = piece.find(qn('w:t'))
                    leaf.text = text[start:stop]
                    if leaf.text != leaf.text.strip():
                        leaf.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
                    run.addprevious(piece)
                p._p.remove(run)
                split = True
        offset = end
    return split


def _simple_run(run):
    if (not run.text.strip() or run.italic or run.font.superscript or run.font.subscript
            or run._r.xpath('./*[not(self::w:rPr or self::w:t or self::w:tab or self::w:br)]')):
        return False
    style = run.style
    seen = set()
    while style and style.style_id not in seen:
        seen.add(style.style_id)
        if style.font.italic or style.font.superscript or style.font.subscript:
            return False
        style = style.base_style
    return True


def _text(p, rule, *, code=False):
    """Write explicit properties in isolated table or code text only."""
    if p._p.xpath('.//w:fldChar | .//w:instrText'):
        return
    items = [dict(run=run, protected=not _simple_run(run)) for run in p.runs]
    if not code and TEX.search(p.text):
        if p.hyperlinks:
            return
        if protect_inline(dict(paragraph=p, runs=items)):
            items = [dict(run=run, protected=not _simple_run(run)) for run in p.runs]
            protect_inline(dict(paragraph=p, runs=items))
    for item in items:
        if item['protected']:
            continue
        run = item['run']
        if 'font' in rule:
            run.font.name = rule['font']
            fonts = run._r.rPr.rFonts
            fonts.set(qn('w:eastAsia'), rule['font'])
            for slot in ('ascii', 'hAnsi', 'eastAsia'):
                fonts.attrib.pop(qn('w:' + slot + 'Theme'), None)
        if 'size' in rule:
            run.font.size = Pt(rule['size'])
        if 'bold' in rule:
            run.bold = rule['bold']


def _table(table, rule, label, pending):
    if 'align' in rule:
        if rule['align'] not in TABLE_ALIGN or table._tbl.xpath('./w:tblPr/w:tblpPr'):
            pending.append(label + ' 复杂表格布局，保留原对齐')
        else:
            table.alignment = TABLE_ALIGN[rule['align']]
    if table._tbl.xpath('.//w:tbl'):
        pending.append(label + ' 嵌套表格内部保留')
    # Address each physical cell once. row.cells aliases cells in merged ranges.
    for index, row in enumerate(table.rows):
        header = not index or row._tr.xpath('./w:trPr/w:tblHeader[not(@w:val="0" or @w:val="false")]')
        style = dict(rule)
        if header and 'header_bold' in rule:
            style['bold'] = rule['header_bold']
        for node in row._tr.xpath('./w:tc/w:p'):
            _text(Paragraph(node, table), style)


def _width(section, p):
    if section is None or None in (section.page_width, section.left_margin, section.right_margin):
        return 0
    fmt = p.paragraph_format
    style = p.style.paragraph_format if p.style is not None else None
    used = section.left_margin + section.right_margin + (section.gutter or 0)
    for key in ('left_indent', 'right_indent', 'first_line_indent'):
        value = getattr(fmt, key)
        if value is None and style is not None:
            value = getattr(style, key)
        used += max(0, value or 0)
    return max(0, section.page_width - used)


def _standalone(p):
    return (not p.text.strip() and len(p._p.xpath('./w:r/w:drawing/wp:inline')) == 1
            and not p._p.xpath('.//m:oMath | .//w:object | .//wp:anchor | .//w:br | .//w:tab'))


def _pictures(p, section, rule, label, pending):
    inline = p._p.xpath('./w:r/w:drawing/wp:inline[a:graphic/a:graphicData/pic:pic]')
    if not inline or p._p.xpath('.//wp:anchor | .//w:object'):
        pending.append(label + ' 非独立内嵌图片，保留原布局')
        return
    if 'align' in rule:
        if _standalone(p):
            p.alignment = ALIGN[rule['align']]
        else:
            pending.append(label + ' 与正文混排，保留段落对齐')
    if not rule.get('fit_page') and 'max_width_cm' not in rule:
        return
    width = _width(section, p)
    if 'max_width_cm' in rule:
        cap = Cm(rule['max_width_cm'])
        width = min(width, cap) if width else cap
    for node in inline:
        shape = InlineShape(node)
        if not width or not shape.width or not shape.height or not node.xpath('.//pic:spPr/a:xfrm/a:ext'):
            pending.append(label + ' 尺寸或页边距不明确')
        elif shape.width > width:
            height = max(1, round(shape.height * width / shape.width))
            shape.width = width
            shape.height = height


def _equation_stops(p, section):
    width = _width(section, p)
    if not width:
        return False
    stops = p.paragraph_format.tab_stops
    target = [(Twips(round(width / 1270)), WD_TAB_ALIGNMENT.CENTER),
              (Twips(round(width / 635)), WD_TAB_ALIGNMENT.RIGHT)]
    if len(stops):
        return [(s.position, s.alignment) for s in stops] == target
    for position, alignment in target:
        stops.add_tab_stop(position, alignment)
    return True


def _latex_formula(p, section, rule, label, pending):
    # A right tab must precede only the literal equation number. Preserve the
    # expression and all original spaces, including spaces before the number.
    number = re.search(r'[（(]\s*\d+(?:[-.．–]\d+)*\s*[）)]\s*$', p.text)
    if not number or rule.get('number_align') != 'right':
        if 'align' in rule:
            p.alignment = ALIGN[rule['align']]
        return
    if (len(p.runs) != 1 or p._p.xpath(COMPLEX) or rule.get('align') not in (None, 'center')
            or not TEX.fullmatch(p.text[:number.start()].strip())):
        pending.append(label + ' 文本公式含复杂编号，保留布局')
        return
    run = p.runs[0]._r
    leaves = run.xpath('./*[not(self::w:rPr)]')
    tags = [node.tag for node in leaves]
    old = [qn('w:t')]
    aligned = [qn('w:tab'), qn('w:t'), qn('w:tab'), qn('w:t')]
    if tags not in (old, aligned) or not _equation_stops(p, section):
        pending.append(label + ' 文本公式已有自定义布局')
        return
    if tags == old:
        leaf = leaves[0]
        suffix = deepcopy(leaf)
        suffix.text = number[0]
        leaf.text = leaf.text[:number.start()]
        leaf.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
        leaf.addprevious(OxmlElement('w:tab'))
        run.append(OxmlElement('w:tab'))
        run.append(suffix)
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT


def _formula(p, section, rule, label, pending):
    math = p._p.xpath('./m:oMath | ./m:oMathPara')
    number = NUMBER.fullmatch(p.text.strip())
    if p.text.strip() and not number:
        # Inline OMML belongs to the surrounding paragraph, never align it separately.
        return
    if len(math) != 1 or p._p.xpath(COMPLEX + ' | .//w:drawing'):
        pending.append(label + ' 复杂公式布局，保留原格式')
        return
    align = rule.get('align')
    if number and rule.get('number_align') == 'right':
        runs = [r for r in p.runs if r.text.strip()]
        tabs = p._p.xpath('./w:r/w:tab')
        math_index = p._p.index(math[0])
        positioned = (len(tabs) == 2 and p._p.index(tabs[0].getparent()) < math_index
                      and p._p.index(tabs[1].getparent()) > math_index)
        if (not runs or math[0].getnext() is None or align not in (None, 'center')
                or p._p.index(runs[0]._r) < math_index or (tabs and not positioned)
                or not _equation_stops(p, section)):
            pending.append(label + ' 无法安全设置公式编号制表位')
            return
        if not tabs:
            for element in (math[0], runs[0]._r):
                tab = OxmlElement('w:r')
                tab.append(OxmlElement('w:tab'))
                element.addprevious(tab)
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    elif align:
        p.alignment = ALIGN[align]
    if align and math[0].tag == qn('m:oMathPara'):
        props = math[0].find(qn('m:oMathParaPr'))
        if props is None:
            props = OxmlElement('m:oMathParaPr')
            math[0].insert(0, props)
        jc = props.find(qn('m:jc'))
        if jc is None:
            jc = OxmlElement('m:jc')
            props.append(jc)
        jc.set(qn('m:val'), align)


def _caption(p, item, label, changes, pending):
    position = item['rule']['position']
    node = p._p
    table = item['kind'] == 'table_caption'

    def matches(other):
        if other is None:
            return False
        if table:
            return other.tag == qn('w:tbl')
        return (other.tag == qn('w:p') and not other.xpath('.//w:t')
                and len(other.xpath('./w:r/w:drawing/wp:inline')) == 1)

    previous, following = node.getprevious(), node.getnext()
    correct, candidate = (following, previous) if position == 'above' else (previous, following)
    moving = not matches(correct)
    adjacent = candidate if moving else correct
    if (not matches(adjacent) or node.xpath(COMPLEX) or adjacent.xpath(COMPLEX)
            or adjacent.xpath('./w:tblPr/w:tblpPr') or node.xpath('.//w:drawing | .//m:oMath')):
        pending.append(label + ' 题注关联或布局不明确，保留位置')
        return
    if moving:
        if position == 'above':
            adjacent.addprevious(node)
        else:
            adjacent.addnext(node)
        changes.append(label + ' 调整题注位置')
    # Keep the upper paragraph attached to its object, including across page breaks.
    if position == 'above' or not table:
        upper = p if position == 'above' else Paragraph(adjacent, p._parent)
        if not upper.paragraph_format.keep_with_next:
            upper.paragraph_format.keep_with_next = True
            changes.append(label + ' 题注与对象同页')


def apply_special(doc, rules, plan, paragraph_format):
    """Apply only declared object rules and report mutations and unresolved layouts."""
    changes, pending = [], []
    if rules.get('table'):
        for index, table in enumerate(doc.tables, 1):
            label = f'表格 {index}'
            before = table._tbl.xml
            _table(table, rules['table'], label, pending)
            if before != table._tbl.xml:
                changes.append(label + ' 调整格式')
    if (not any(rules.get(key) for key in ('code', 'image', 'formula'))
            and not any(item['kind'] in ('caption', 'table_caption', 'formula') for item in plan.values())):
        return changes, pending
    sections = list(doc.sections) or [None]
    section_index = 0
    fenced = False
    captions = []
    for index, p in enumerate(doc.paragraphs, 1):
        section = sections[section_index]
        if p._p.xpath('./w:pPr/w:sectPr') and section_index + 1 < len(sections):
            section_index += 1
        key = p._p.get(PARA_ID)
        item = plan.get(key)
        if item and not enabled(item):
            continue
        if p.text.strip().startswith(('~~~', chr(96) * 3)):
            fenced = not fenced
            continue
        before = p._p.xml
        label = f'第 {index} 段'
        if item and item['kind'] in ('caption', 'table_caption') and item['rule'].get('position'):
            captions.append((p, item, label))
        if rules.get('image') and p._p.xpath('.//w:drawing | .//w:pict'):
            _pictures(p, section, rules['image'], label + ' 图片', pending)
        if p._p.xpath('./m:oMath | ./m:oMathPara'):
            formula = item['rule'] if item and item['kind'] == 'formula' else rules.get('formula')
            if formula:
                _formula(p, section, formula, label + ' 公式', pending)
        elif item and item['kind'] == 'formula':
            _latex_formula(p, section, item['rule'], label + ' 公式', pending)
        if not item and rules.get('code') and (fenced or any(
                CODE_STYLE.search(style.name or '') for style in _style_chain(p.style))):
            paragraph_format(p, rules['code'], None)
            _text(p, rules['code'], code=True)
        if before != p._p.xml:
            kind = '代码'
            if p._p.xpath('.//w:drawing'):
                kind = '图片'
            elif p._p.xpath('.//m:oMath') or (item and item['kind'] == 'formula'):
                kind = '公式'
            changes.append(label + ' 调整' + kind)
    for args in captions:
        _caption(*args, changes, pending)
    return changes, pending
