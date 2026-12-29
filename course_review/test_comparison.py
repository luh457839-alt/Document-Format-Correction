import json
from io import BytesIO
from base64 import b64decode

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.shared import Cm, Pt

from .comparison import compare
from .perception import scan


PNG = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')


def pack(doc):
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


def fields(row):
    return {item['field'] for item in row['changes']}


def test_numbering_and_repeated_context():
    doc = Document()
    doc.add_paragraph('说明')
    p = doc.add_paragraph('说明')
    doc.add_paragraph('步骤', 'List Number')
    doc.add_paragraph('2. 步骤', 'List Number')
    raw = pack(doc)
    scan(doc)
    p.runs[0].text = '1.1 说明'
    p.style = 'Heading 2'
    doc.paragraphs[-1].runs[0].text = '步骤'
    rows = compare(raw, pack(doc))
    assert len(rows) == 4
    assert not fields(rows[0])
    assert rows[1]['target'] == '00000002'
    assert {'numbering', 'role'} <= fields(rows[1])
    assert [r['after']['number'] for r in rows[-2:]] == ['1.', '2.']
    assert 'dedupe' in fields(rows[-1])
    assert not any(r['moved'] for r in rows)


def test_inherited_changes_and_partial_run():
    doc = Document()
    p = doc.add_paragraph('前文段落')
    term = p.add_run('x')
    p.add_run('2').font.superscript = True
    raw = pack(doc)
    term.italic = True
    term.bold = True
    doc.styles['Normal'].font.size = Pt(14)
    row, = compare(raw, pack(doc))
    assert {'size', 'bold', 'italic'} <= fields(row)
    assert row['after']['runs'][-1]['vertical'] == 'superscript'
    assert row['after']['size'] == 14


def test_table_image_math_code_and_caption_move():
    doc = Document()
    table = doc.add_table(rows=2, cols=1)
    table.cell(0, 0).text = '时间'
    table.cell(1, 0).text = '1'
    caption = doc.add_paragraph('图1 结果')
    shape = doc.add_picture(BytesIO(PNG), width=Cm(3))
    pic = doc.paragraphs[-1]
    math = doc.add_paragraph()
    node = OxmlElement('m:oMath')
    run = OxmlElement('m:r')
    token = OxmlElement('m:t')
    token.text = 'x+y'
    run.append(token)
    node.append(run)
    math._p.append(node)
    style = doc.styles.add_style('Code Block', WD_STYLE_TYPE.PARAGRAPH)
    doc.add_paragraph('int main();', style)
    raw = pack(doc)
    assert all(not r['changes'] and not r['moved'] for r in compare(raw, raw))
    table.cell(0, 0).paragraphs[0].runs[0].bold = True
    table.cell(1, 0).paragraphs[0].runs[0].font.size = Pt(15)
    shape.width = Cm(4)
    pic._p.addnext(caption._p)
    math.alignment = WD_ALIGN_PARAGRAPH.CENTER
    style.font.name = 'Consolas'
    rows = compare(raw, pack(doc))
    json.dumps(rows)
    table, image, moved, formula, code = rows
    assert table['target'] == '@table'
    assert {'size', 'header_bold'} <= fields(table)
    assert table['after']['cells'] == [['时间'], ['1']]
    assert image['target'] == '@image'
    assert image['before']['src'].startswith('data:image/png;base64,')
    assert image['after']['width_cm'] == 4 and 'max_width_cm' in fields(image)
    assert moved['moved'] and 'position' in fields(moved)
    assert formula['target'] == '@formula' and formula['after']['text'] == 'x+y'
    assert 'align' in fields(formula)
    assert code['target'] == '@code' and 'font' in fields(code)


def test_insert_and_delete_without_native_anchors():
    left, right = Document(), Document()
    for text in ['首段', '移除', '末段']:
        left.add_paragraph(text)
    for text in ['新增', '首段', '末段']:
        right.add_paragraph(text)
    rows = compare(pack(left), pack(right))
    assert len(rows) == len({r['id'] for r in rows}) == 4
    assert not any(r['moved'] for r in rows)
    assert [r['after']['text'] for r in rows if r['before'] is None] == ['新增']
    assert [r['before']['text'] for r in rows if r['after'] is None] == ['移除']
    assert [r['after_id'] for r in rows if r['after']] == ['00000001', '00000002', '00000003']


def test_math_tabs_and_inline_equation_context():
    from docx.enum.text import WD_TAB_ALIGNMENT

    doc = Document()
    p = doc.add_paragraph('前文')
    math = OxmlElement('m:oMath')
    token = OxmlElement('m:t')
    token.text = 'x²'
    math.append(token)
    p._p.append(math)
    p.add_run('后文')
    eq = doc.add_paragraph('$a=b$（1）')
    raw = pack(doc)
    eq.paragraph_format.tab_stops.add_tab_stop(Cm(8), WD_TAB_ALIGNMENT.CENTER)
    eq.paragraph_format.tab_stops.add_tab_stop(Cm(16), WD_TAB_ALIGNMENT.RIGHT)
    eq.runs[0].text = '\t$a=b$\t（1）'
    inline, display = compare(raw, pack(doc))
    assert inline['after']['kind'] == 'paragraph' and inline['after']['text'] == '前文x²后文'
    assert display['target'] == '@formula'
    assert fields(display) == {'number_align', 'align'}


def test_reordered_anchor_and_manual_renumber():
    doc = Document()
    first = doc.add_paragraph('1.1.1 主题')
    other = doc.add_paragraph('保留')
    doc.add_paragraph('保留')
    ids = [r['id'] for r in scan(doc)]
    raw = pack(doc)
    first.runs[0].text = '1.1.2 主题'
    other._p.addnext(first._p)
    rows = compare(raw, pack(doc))
    assert [r['id'] for r in rows] == [ids[1], ids[0], ids[2]]
    assert sum(r['moved'] for r in rows) == 1
    assert 'numbering' in fields(rows[1])


def test_unknown_drawing_preserves_row_without_remote_preview():
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml.ns import qn

    doc = Document()
    doc.add_picture(BytesIO(PNG))
    ref = doc.part.relate_to('https://example.invalid/image.png', RT.IMAGE, is_external=True)
    doc.element.xpath('//a:blip')[0].set(qn('r:embed'), ref)
    raw = pack(doc)
    row, = compare(raw, raw)
    assert row['target'] == '@image' and row['after']['src'] == ''
    assert 'example.invalid' not in json.dumps(row)


def test_duplicate_manual_number_edit_before_first_save():
    doc = Document()
    doc.add_paragraph('重复')
    doc.add_paragraph('重复')
    before = pack(doc)
    doc.paragraphs[0].runs[0].text = '1. 重复'
    rows = compare(before, pack(doc))
    assert len(rows) == 2
    assert fields(rows[0]) == {'numbering'} and rows[0]['id'] == '00000001'
    assert not rows[1]['changes']


def test_only_table_size_changed_and_reversed():
    doc = Document()
    doc.add_paragraph('表1 项目')
    table = doc.add_table(rows=2, cols=2)
    for cell in table._cells:
        cell.paragraphs[0].add_run('参数').font.size = Pt(9)
    original = pack(doc)
    for cell in table._cells:
        cell.paragraphs[0].runs[0].font.size = Pt(11)
    changed = pack(doc)
    for left, right, sizes in [(original, changed, (9, 11)), (changed, original, (11, 9))]:
        caption, table = compare(left, right)
        assert not fields(caption) and not caption['moved']
        assert table['changes'] == [dict(field='size', before=sizes[0], after=sizes[1])]


def test_real_highlight_shading_and_safe_offsets():
    from docx.enum.text import WD_COLOR_INDEX
    from docx.oxml.ns import qn
    from docx.shared import RGBColor

    doc = Document()
    p = doc.add_paragraph('中文😀')
    second = p.add_run('相邻')
    p.add_run('x').font.superscript = True
    p.add_run('结尾')
    original = pack(doc)
    doc.styles['Normal'].font.underline = True
    second.font.highlight_color = WD_COLOR_INDEX.YELLOW
    second.font.color.rgb = RGBColor.from_string('334455')
    for parent, color in [(p._p.get_or_add_pPr(), 'DDEEFF'), (second._r.rPr, 'EEDDFF')]:
        node = OxmlElement('w:shd')
        node.set(qn('w:fill'), color)
        parent.append(node)
    row, = compare(original, pack(doc))
    block = row['after']
    assert block['shading'] == 'DDEEFF'
    assert block['selectable'] and block['spans'] == [{'start': 0, 'end': 5}, {'start': 6, 'end': 8}]
    assert block['runs'][1]['highlight'] == 'yellow'
    assert block['runs'][1]['underline'] and block['runs'][1]['color'] == '334455'
    assert block['runs'][1]['shading'] == 'EEDDFF'
    assert {'highlight', 'color', 'underline', 'shading'} <= fields(row)


def test_formula_and_link_selection_protection():
    doc = Document()
    p = doc.add_paragraph('A')
    link = OxmlElement('w:hyperlink')
    link.append(p.add_run('网址')._r)
    p._p.append(link)
    p.add_run('B')
    p.add_run('$x$')
    p.add_run('C')
    original = pack(doc)
    row, = compare(original, original)
    for run in row['after']['runs']:
        if run['text'] in ('网址', '$x$'):
            assert not run['selectable']


def test_tex_spans_tabs_and_multiparagraph_fields():
    from docx.oxml.ns import qn
    doc = Document()
    doc.add_paragraph('前$x$后\t文')
    begin = OxmlElement('w:fldChar')
    begin.set(qn('w:fldCharType'), 'begin')
    doc.add_paragraph('域起点').runs[0]._r.append(begin)
    doc.add_paragraph('域内段落')
    end = OxmlElement('w:fldChar')
    end.set(qn('w:fldCharType'), 'end')
    doc.add_paragraph('域结束').runs[0]._r.append(end)
    doc.add_paragraph('普通文本').runs[0].italic = True
    raw = pack(doc)
    blocks = [row['after'] for row in compare(raw, raw)]
    assert blocks[0]['spans'] == [dict(start=0, end=1), dict(start=4, end=7)]
    assert all(not b['editable'] for b in blocks[1:4])
    assert blocks[-1]['selectable']


def test_object_anchor_counts_word_paragraphs_separately_from_tables():
    doc = Document()
    doc.add_paragraph('一、测试')
    doc.add_table(rows=1, cols=1)
    doc.add_picture(BytesIO(PNG))
    doc.add_paragraph('图 1 样例')
    raw = pack(doc)
    rows = compare(raw, raw)
    assert [(r['before']['kind'], r['before'].get('paragraph_index')) for r in rows] == [
        ('paragraph', 1), ('table', None), ('image', 2), ('paragraph', 3)]


def test_table_layout_merges_and_paragraph_alignment():
    doc = Document()
    table = doc.add_table(rows=3, cols=2)
    title = table.cell(0, 0).merge(table.cell(0, 1))
    title.text = '表头'
    title.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.add_paragraph('第二行').alignment = WD_ALIGN_PARAGRAPH.RIGHT
    table.cell(1, 0).merge(table.cell(2, 0)).text = '跨行'
    raw = pack(doc)
    block = compare(raw, raw)[0]['after']
    layout = block['cell_layout']
    assert layout[0][0]['columns'] == 2
    assert [p['align'] for p in layout[0][0]['paragraphs']] == ['center', 'right']
    assert layout[1][0]['rows'] == 2 and layout[2][0]['rows'] == 0
    assert len(block['column_widths']) == 2
