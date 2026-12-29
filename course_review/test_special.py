from base64 import b64decode
from io import BytesIO

import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from .package import check_package
from .perception import scan
from .writer import repair, verify


PNG = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')


def pack(doc):
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


def task(kind, prefix='', **rule):
    return dict(kind=kind, rule=rule, prefix=prefix, skip=kind == 'skip')


def run(doc, tasks, rules=None):
    original = pack(doc)
    plan = {row['id']: item for row, item in zip(scan(doc), tasks, strict=True)}
    roles = {key: (1 if item['kind'] == 'heading' else 0) for key, item in plan.items()}
    rules = rules or {}
    data = repair(original, roles, rules, plan=plan)
    check_package(data)
    result = verify(original, data, roles, rules, plan=plan)
    assert result['effective'] and result['fingerprint'], result['errors']
    again = repair(data, roles, rules, plan=plan)
    assert data == again
    assert not verify(data, again, roles, rules, plan=plan)['special_changes']
    return Document(BytesIO(data)), result


def test_list_emphasis_and_rules_do_not_leak():
    doc = Document()
    p = doc.add_paragraph('装载样本', 'List Number')
    p.paragraph_format.first_line_indent = Pt(-14)
    p = doc.add_paragraph('重点：')
    p.runs[0].bold = True
    p.add_run('正常部分')
    doc.add_paragraph('保留').style = 'Title'
    doc.add_paragraph('前文 $x_1 + n^2$ 后文').runs[0].font.size = Pt(10)
    out, _ = run(doc, [task('list', font='宋体', size=12, indent=24),
                       task('emphasis', size=12), task('skip'), task('body', size=12)],
                 {'0': dict(bold=False, font='黑体')})
    first, second, third, last = out.paragraphs
    assert first.style.name == 'List Number'
    assert first.paragraph_format.first_line_indent.pt == -14
    assert scan(out)[0]['font'] == '宋体'
    assert second.runs[0].bold and not second.runs[1].bold
    assert third.style.name == 'Title'
    assert last.text == '前文 $x_1 + n^2$ 后文'
    assert [r.font.size.pt for r in last.runs] == [12, 10, 12]


def test_direct_prefix_and_immunity():
    doc = Document()
    doc.add_paragraph('引言')
    doc.add_paragraph('保留', 'List Number')
    doc.add_paragraph('3. 已有')
    p = doc.add_paragraph('结果')
    field = OxmlElement('w:fldSimple')
    field.set(qn('w:instr'), 'PAGE')
    p._p.append(field)
    out, result = run(doc, [task('heading', f'{i}. ') for i in range(1, 5)])
    assert [p.text for p in out.paragraphs] == ['1. 引言', '保留', '3. 已有', '结果']
    assert result['added_prefixes'] == {'00000001': '1. '}
    assert result['special_pending']


def test_latex_title_with_prefix_and_mixed_runs():
    doc = Document()
    p = doc.add_paragraph('分析 $n')
    p.add_run('^2$ 的迭代')
    out, result = run(doc, [task('heading', '2. ', size=16)])
    assert out.paragraphs[0].text == '2. 分析 $n^2$ 的迭代'
    assert result['added_prefixes'] == {'00000001': '2. '}


def test_list_link_and_numbering_metadata_are_immutable():
    doc = Document()
    p = doc.add_paragraph('步骤', 'List Number')
    p._p.get_or_add_pPr().get_or_add_numPr().get_or_add_numId().val = 5
    link = OxmlElement('w:hyperlink')
    link.set(qn('w:anchor'), 'section')
    link.append(p.add_run('链接')._r)
    p._p.append(link)
    out, _ = run(doc, [task('list', size=15, bold=True)])
    assert out.paragraphs[0].runs[0].font.size.pt == 15
    assert out.paragraphs[0].hyperlinks[0].runs[0].font.size is None
    key = scan(doc)[0]['id']
    out.paragraphs[0]._p.pPr.numPr.numId.val = 4
    result = verify(pack(doc), pack(out), {key: 0}, {}, plan={key: task('list', size=15, bold=True)})
    assert not result['fingerprint']


def test_bold_can_be_explicitly_removed():
    doc = Document()
    p = doc.add_paragraph('重点：')
    p.runs[0].bold = True
    p.add_run('正文。')
    out, _ = run(doc, [task('emphasis', bold=False)])
    assert not scan(out)[0]['bold']


def test_table_and_picture_and_captions():
    doc = Document()
    table = doc.add_table(2, 1)
    table.cell(0, 0).text = '列名'
    table.cell(1, 0).text = '内容'
    doc.add_paragraph('表1 结果')
    doc.add_paragraph('图1 效果')
    doc.add_picture(BytesIO(PNG), width=Cm(22))
    rules = dict(table=dict(font='宋体', size=10.5, header_bold=True, align='center'),
                 image=dict(max_width_cm=10, fit_page=True, align='center'))
    out, result = run(doc, [task('table_caption', position='above'), task('caption', position='below')], rules)
    assert not result['special_pending'] and result['special_changes']
    table = out.tables[0]
    assert table.alignment == WD_TABLE_ALIGNMENT.CENTER
    assert table.cell(0, 0).paragraphs[0].runs[0].bold
    body = table.cell(1, 0).paragraphs[0].runs[0]
    assert not body.bold and body.font.size.pt == 10.5 and body.font.name == '宋体'
    assert table._tbl.getprevious() is out.paragraphs[0]._p
    assert out.paragraphs[0].paragraph_format.keep_with_next
    assert out.paragraphs[-2].paragraph_format.keep_with_next
    assert out.paragraphs[-1].text == '图1 效果'
    assert out.paragraphs[-2].alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert out.inline_shapes[0].width == out.inline_shapes[0].height == Cm(10)
    body.text = '替换'
    assert not verify(pack(doc), pack(out), {}, rules, plan={})['fingerprint']


def test_code_styles_and_fences():
    doc = Document()
    doc.styles.add_style('Code Block', WD_STYLE_TYPE.PARAGRAPH)
    doc.add_paragraph('log(x);', 'Code Block')
    doc.add_paragraph('~~~')
    doc.add_paragraph('  x = 3')
    doc.add_paragraph('~~~')
    doc.add_paragraph('正文')
    out, result = run(doc, [task('skip')], {'code': dict(font='Consolas', line=1)})
    for p in [out.paragraphs[0], out.paragraphs[2]]:
        assert p.runs[0].font.name == 'Consolas'
        assert p.paragraph_format.line_spacing == 1
    assert out.paragraphs[-1].runs[0].font.name is None
    assert result['special_changes']


def test_image_page_cap_and_ratio_are_verified():
    doc = Document()
    doc.add_picture(BytesIO(PNG), width=Cm(30), height=Cm(10))
    rule = {'image': {'fit_page': True, 'align': 'center'}}
    out, _ = run(doc, [], rule)
    image = out.inline_shapes[0]
    section = out.sections[0]
    assert image.width == section.page_width - section.left_margin - section.right_margin
    assert abs(image.width - 3 * image.height) <= 1
    image.height = Cm(10)
    result = verify(pack(doc), pack(out), {}, rule, plan={})
    assert not result['fingerprint'] and not result['effective']


def test_inherited_code_style():
    doc = Document()
    style = doc.styles.add_style('Snippet', WD_STYLE_TYPE.PARAGRAPH)
    style.base_style = doc.styles.add_style('Code Block', WD_STYLE_TYPE.PARAGRAPH)
    doc.add_paragraph('return 2;', style)
    out, _ = run(doc, [], {'code': {'font': 'Consolas'}})
    assert out.paragraphs[0].runs[0].font.name == 'Consolas'


def test_skip_only_keeps_original_archive():
    doc = Document()
    doc.add_paragraph('保留')
    original = pack(doc)
    key = scan(doc)[0]['id']
    out = repair(original, {key: -1}, {}, plan={key: task('skip')})
    assert out == original


def test_nested_numbering_unchanged():
    from copy import deepcopy

    doc = Document()
    root = doc.part.numbering_part.element
    definition = root.xpath('./w:abstractNum[@w:abstractNumId="7"]')[0]
    definition.find(qn('w:multiLevelType')).set(qn('w:val'), 'multilevel')
    sub = deepcopy(definition.find(qn('w:lvl')))
    sub.set(qn('w:ilvl'), '1')
    sub.remove(sub.find(qn('w:pStyle')))
    sub.find(qn('w:lvlText')).set(qn('w:val'), '%1.%2')
    definition.append(sub)
    for depth in (0, 1, 1, 0):
        p = doc.add_paragraph('内容', 'List Number')
        p.paragraph_format.first_line_indent = Pt(-12)
        num = p._p.get_or_add_pPr().get_or_add_numPr()
        num.get_or_add_numId().val = 5
        num.get_or_add_ilvl().val = depth
    out, result = run(doc, [task('list', font='黑体', size=12, indent=24)] * 4)
    assert [p._p.pPr.xml for p in out.paragraphs] == [p._p.pPr.xml for p in doc.paragraphs]
    assert all(r['font'] == '黑体' for r in scan(out))
    assert not result['removed_prefixes']


def test_table_style_does_not_overwrite_latex():
    doc = Document()
    table = doc.add_table(1, 1)
    table.cell(0, 0).text = '数量 $x$'
    out, _ = run(doc, [], {'table': {'font': 'Arial', 'header_bold': True}})
    ordinary, math = out.tables[0].cell(0, 0).paragraphs[0].runs
    assert ordinary.font.name == 'Arial' and ordinary.bold
    assert math.font.name is None and not math.bold


def test_mixed_equation_number_tabs_are_preserved():
    doc = Document()
    p = doc.add_paragraph()
    p._p.append(OxmlElement('m:oMath'))
    p.add_run('\t\t(3)')
    formula = dict(align='center', number_align='right')
    _, result = run(doc, [task('formula', **formula)], {'formula': formula})
    assert result['special_pending'] and not result['special_changes']


def _review_source():
    doc = Document()
    doc.add_paragraph('ordinary')
    doc.add_paragraph('列表', 'List Number')
    doc.add_paragraph('标题')
    doc.add_paragraph('调整角色')
    keys = [r['id'] for r in scan(doc)]
    plan = {keys[0]: task('body', size=12), keys[1]: task('list', font='黑体'),
            keys[2]: task('heading', size=16), keys[3]: task('body', size=12)}
    roles = dict(zip(keys, [0, 0, 1, 0]))
    original = pack(doc)
    out = repair(original, roles, {}, plan=plan)
    assert verify(original, out, roles, {}, plan=plan)['effective']
    return original, out, roles, plan


def test_incremental_reuses_only_stable_paragraphs(monkeypatch):
    from . import writer

    original, out, roles, plan = _review_source()
    cached = writer.freeze_edits(out, plan, roles)
    assert cached.keys() == plan.keys()
    assert repair(out, roles, {}, plan=plan, reuse=cached) == out
    body, listing, title, changed = plan
    plan[title]['prefix'] = '1. '
    plan[changed] = task('heading', size=14)
    roles[changed] = 2
    full = repair(original, roles, {}, plan=plan)
    visits = []
    render = writer._paragraph

    def traced(p, rule, level):
        visits.append(p._p.get(qn('w14:paraId')))
        render(p, rule, level)

    monkeypatch.setattr(writer, '_paragraph', traced)
    partial = repair(original, roles, {}, plan=plan, reuse=cached)
    assert visits == [title, changed]
    assert partial == full
    check_package(partial)
    assert verify(original, partial, roles, {}, plan=plan)['effective']
    assert title not in writer.freeze_edits(partial, plan, roles)
    visits.clear()
    repair(original, roles, {}, plan=plan, reuse=cached, retry_ids=[listing])
    assert visits == [listing, title, changed]


def test_cached_text_still_goes_through_full_fingerprint():
    from .writer import freeze_edits

    original, out, roles, plan = _review_source()
    cached = freeze_edits(out, plan, roles)
    first = next(iter(plan))
    cached[first] = cached[first].replace(b'ordinary', b'unapproved')
    candidate = repair(original, roles, {}, plan=plan, reuse=cached)
    result = verify(original, candidate, roles, {}, plan=plan)
    assert not result['fingerprint'] and not result['effective']


def test_reuse_requires_matching_key_and_plan():
    from .writer import freeze_edits

    original, out, roles, plan = _review_source()
    cached = freeze_edits(out, plan, roles)
    first, listing, title, last = plan
    cached[first] = cached[last]
    cached[listing] = b'<broken'
    plan[title]['rule']['size'] = 20
    full = repair(original, roles, {}, plan=plan)
    assert repair(original, roles, {}, plan=plan, reuse=cached) == full


def test_complex_structure_is_not_frozen():
    from .writer import freeze_edits

    doc = Document()
    for tag in ('w:bookmarkStart', 'w:fldSimple', 'm:oMath', 'w:hyperlink'):
        doc.add_paragraph('复杂')._p.append(OxmlElement(tag))
    doc.add_paragraph('文本和图片').add_run().add_picture(BytesIO(PNG))
    doc.add_paragraph('含 $x^2$ 的正文')
    doc.add_paragraph('另起一页').paragraph_format.page_break_before = True
    doc.add_paragraph('加标').add_run('n').font.superscript = True
    doc.add_paragraph('图1 题注')
    doc.add_paragraph('print(1)')
    doc.add_paragraph('跳过')
    kinds = ['body'] * 8 + ['caption', 'code', 'skip']
    plan = {r['id']: task(kind, size=12) for r, kind in zip(scan(doc), kinds, strict=True)}
    roles = dict.fromkeys(plan, 0)
    assert not freeze_edits(pack(doc), plan, roles)


def test_cross_paragraph_fields_never_enter_reuse_pool():
    from .writer import freeze_edits

    doc = Document()
    for marker in ('begin', None, 'end', None):
        p = doc.add_paragraph('显示文本')
        if marker:
            tag = OxmlElement('w:fldChar')
            tag.set(qn('w:fldCharType'), marker)
            p.add_run()._r.append(tag)
    plan = {row['id']: task('body', font='宋体') for row in scan(doc)}
    cached = freeze_edits(pack(doc), plan, dict.fromkeys(plan, 0))
    assert list(cached) == ['00000004']


def test_skip_only_stays_byte_identical_with_reuse():
    from .writer import freeze_edits

    original, out, roles, plan = _review_source()
    cached = freeze_edits(out, plan, roles)
    skipped = {key: task('skip') for key in roles}
    assert repair(original, roles, {}, plan=skipped, reuse=cached) == original


def test_plain_latex_equation_number_right():
    doc = Document()
    doc.add_paragraph('$$x=2$$ (1)')
    out, result = run(doc, [task('formula', align='center', number_align='right')])
    p = out.paragraphs[0]
    assert p.text == '\t$$x=2$$ \t(1)'
    assert p.paragraph_format.tab_stops[1].alignment == WD_TAB_ALIGNMENT.RIGHT
    assert result['special_changes']


def test_plain_body_demotion_with_empty_format_rule():
    doc = Document()
    doc.add_heading('这是一段误标为标题的正文。', 2)
    out, _ = run(doc, [task('body')])
    assert out.paragraphs[0].style.name == 'Normal'


def test_illegal_prefix_change_detected():
    doc = Document()
    doc.add_paragraph('代码结构')
    original = pack(doc)
    key = scan(doc)[0]['id']
    plan = {key: task('heading', '2. ')}
    candidate = Document(BytesIO(repair(original, {key: 1}, {}, plan=plan)))
    candidate.paragraphs[0].runs[0].text = '3. 代码结构'
    result = verify(original, pack(candidate), {key: 1}, {}, plan=plan)
    assert not result['fingerprint'] and not result['special_changes']


def test_no_op_when_only_unsafe_caption_is_planned():
    doc = Document()
    doc.add_paragraph('图 2 测试')
    original = pack(doc)
    key = scan(doc)[0]['id']
    plan = {key: task('caption', position='below')}
    out = repair(original, {key: -1}, {}, plan=plan)
    assert out == original
    result = verify(original, out, {key: -1}, {}, plan=plan)
    assert result['effective'] and result['special_pending']


def test_text_gate_independent_of_shared_object_writer(monkeypatch):
    from . import writer

    doc = Document()
    doc.add_table(1, 1).cell(0, 0).text = '原文字'
    original = pack(doc)

    def bad_writer(doc, *args):
        doc.tables[0].cell(0, 0).paragraphs[0].runs[0].text = '被更改'
        return ['误改'], []

    monkeypatch.setattr(writer, 'apply_special', bad_writer)
    candidate = repair(original, {}, {}, plan={})
    assert not verify(original, candidate, {}, {}, plan={})['fingerprint']


def test_display_math_and_equation_number():
    doc = Document()
    for _ in range(2):
        p = doc.add_paragraph()
        math = OxmlElement('m:oMath')
        r = OxmlElement('m:r')
        t = OxmlElement('m:t')
        t.text = 'x=2'
        r.append(t)
        math.append(r)
        p._p.append(math)
    p.add_run('(2-1)')
    formula = dict(align='center', number_align='right')
    out, result = run(doc, [task('formula', **formula)], {'formula': formula})
    assert not result['special_pending']
    first, second = out.paragraphs
    assert first.alignment == WD_ALIGN_PARAGRAPH.CENTER
    stops = second.paragraph_format.tab_stops
    assert [s.alignment for s in stops] == [WD_TAB_ALIGNMENT.CENTER, WD_TAB_ALIGNMENT.RIGHT]
    assert second.text == '\t\t(2-1)'
    assert result['expected_counts']['math'] == 2


@pytest.mark.parametrize('tag', ['w:bookmarkStart', 'w:fldSimple'])
def test_caption_with_structure_is_not_moved(tag):
    doc = Document()
    p = doc.add_paragraph('图1 结果')
    marker = OxmlElement(tag)
    if tag == 'w:bookmarkStart':
        marker.set(qn('w:name'), 'anchor')
        marker.set(qn('w:id'), '1')
        end = OxmlElement('w:bookmarkEnd')
        end.set(qn('w:id'), '1')
        p._p.append(end)
    else:
        marker.set(qn('w:instr'), 'PAGE')
    p._p.insert(0, marker)
    doc.add_picture(BytesIO(PNG))
    out, result = run(doc, [task('caption', position='below')])
    assert out.paragraphs[0].text == '图1 结果'
    assert result['special_pending'] and not result['special_changes']
