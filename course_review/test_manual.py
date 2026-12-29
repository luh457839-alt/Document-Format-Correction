import json
from base64 import b64decode
from hashlib import sha256
from io import BytesIO

import pytest
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from . import manual
from .package import check_package
from .perception import scan


PNG = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')


def save(doc):
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def edit(field, value, target='00000001', **kwargs):
    return dict(field=field, value=value, target=target, **kwargs)


def success(doc, changes):
    data = save(doc)
    audit, out = manual.apply_manual(data, changes)
    assert audit['ok'] and out and all(audit['gates'].values()), audit['errors']
    assert audit['input_sha256'] == sha256(data).hexdigest()
    assert audit['output_sha256'] == sha256(out).hexdigest()
    assert len(audit['operations']) == len(changes)
    assert audit['tokens'] == audit['calls'] == 0
    json.dumps(audit, allow_nan=False)
    check_package(out)
    return Document(BytesIO(out)), audit


def test_span_across_runs_unicode_overlap_and_tabs():
    doc = Document()
    p = doc.add_paragraph('A😀 B')
    p.runs[0].underline = True
    p.add_run('中\t文 C').font.size = Pt(10)
    original = p.text
    out, audit = success(doc, [edit('bold', True, start=1, end=7, selected_text='😀 B中\t文'),
                               edit('size', 14, start=3, end=8, selected_text='B中\t文 '),
                               edit('italic', True, start=4, end=5, selected_text='中'),
                               edit('bold', False, start=6, end=7, selected_text='文'),
                               edit('underline', False, start=2, end=4, selected_text=' B')])
    p = out.paragraphs[0]
    assert p.text == original
    expanded = [run for run in p.runs for _ in run.text]
    assert [bool(r.bold) for r in expanded] == [False] + [True] * 5 + [False] * 3
    assert [bool(r.underline) for r in expanded] == [True, True] + [False] * 7
    assert expanded[4].italic and all(r.font.size.pt == 14 for r in expanded[3:8])
    assert expanded[-1].font.size.pt == 10
    assert audit['operations'][0]['start'] == 1


def test_paragraph_role_and_range_no_text_changes():
    doc = Document()
    doc.add_paragraph('1. 系统设计')
    out, audit = success(doc, [edit('align', 'right'), edit('role', 2), edit('line', 1.5),
                               edit('before', 3), edit('after', 6), edit('indent', 12),
                               edit('font', '黑体', start=3, end=7, selected_text='系统设计')])
    row, = scan(out)
    assert row['text'] == '1. 系统设计'
    assert row['level'] == audit['rows'][0]['applied_role'] == 2
    assert row['runs'][-1]['font'] == '黑体'
    assert [row[k] for k in ('align', 'line', 'before', 'after', 'indent')] == ['right', 1.5, 3, 6, 12]


@pytest.mark.parametrize('case', [edit('role', 4), edit('role', True), edit('indent', -1),
                                  edit('font', '<xml>'), edit('bold', 1), edit('bold', True, start=0),
                                  edit('align', 'right', start=0, end=2), edit('color', 'red'),
                                  edit('italic', True, start=1, end=8), edit('size', 15, start=2, end=2),
                                  edit('size', 13, start=0, end=1, selected_text='错'),
                                  edit('size', 12, '00000002'), edit('size', 10, '@table:0')])
def test_invalid_batch_is_atomic(case):
    doc = Document()
    doc.add_paragraph('原文内容')
    result, out = manual.apply_manual(save(doc), [edit('bold', True), case])
    assert not out and not result['ok'] and result['errors']


@pytest.mark.parametrize('kind', ['field', 'math', 'latex', 'hyperlink'])
def test_protected_selection_rejected(kind):
    doc = Document()
    p = doc.add_paragraph('A')
    if kind == 'field':
        field = OxmlElement('w:fldSimple')
        field.set(qn('w:instr'), 'PAGE')
        p._p.append(field)
    elif kind == 'math':
        p._p.append(OxmlElement('m:oMath'))
    elif kind == 'latex':
        p.add_run('$n$')
    else:
        link = OxmlElement('w:hyperlink')
        link.append(p.add_run('link')._r)
        p._p.append(link)
    p.add_run('B')
    audit, out = manual.apply_manual(save(doc), [edit('bold', True, start=0, end=len(p.text), selected_text=p.text)])
    assert not out and audit['errors']


def test_automatic_list_preserved():
    doc = Document()
    p = doc.add_paragraph('步骤', 'List Number')
    p.paragraph_format.first_line_indent = Pt(-12)
    out, _ = success(doc, [edit('size', 15)])
    assert p._p.pPr.xml == out.paragraphs[0]._p.pPr.xml
    audit, out = manual.apply_manual(save(doc), [edit('indent', 24)])
    assert not out and audit['errors']


def test_only_requested_table_and_picture_change():
    doc = Document()
    for _ in range(2):
        doc.add_picture(BytesIO(PNG), width=Cm(12), height=Cm(6))
        table = doc.add_table(2, 1)
        table.cell(0, 0).text = '标题'
        table.cell(1, 0).text = '正文'
    out, _ = success(doc, [edit('max_width_cm', 8, '@image:2'), edit('align', 'center', '@image:2'),
                           edit('font', 'Arial', '@table:1'), edit('align', 'right', '@table:1'),
                           edit('size', 14, '@table:1'), edit('header_bold', True, '@table:1')])
    assert out.paragraphs[0]._p.xml == doc.paragraphs[0]._p.xml
    assert out.tables[1]._tbl.xml == doc.tables[1]._tbl.xml
    assert out.tables[0].alignment == WD_TABLE_ALIGNMENT.RIGHT
    assert out.tables[0].cell(0, 0).paragraphs[0].runs[0].bold
    assert out.tables[0].cell(1, 0).paragraphs[0].runs[0].font.size.pt == 14
    assert out.inline_shapes[1].width == Cm(8) and out.inline_shapes[1].height == Cm(4)
    assert out.paragraphs[1].alignment == WD_ALIGN_PARAGRAPH.CENTER


def test_repeated_selection_idempotent():
    doc = Document()
    doc.add_paragraph('同一处')
    changes = [edit('bold', True, start=0, end=2, selected_text='同一')]
    _, first = manual.apply_manual(save(doc), changes)
    assert first
    result, out = manual.apply_manual(first, changes)
    assert first == out and result['status'] == 'unchanged'


def test_tampered_result_is_blocked(monkeypatch):
    doc = Document()
    doc.add_paragraph('原件')
    other = Document()
    other.add_paragraph('错误')
    monkeypatch.setattr(manual, '_serialize', lambda *args: save(other))
    audit, out = manual.apply_manual(save(doc), [edit('size', 14)])
    assert not out and not audit['gates']['fingerprint']


def test_typographic_metadata_survives_and_only_selected_runs_split():
    from docx.enum.text import WD_COLOR_INDEX

    doc = Document()
    p = doc.add_paragraph('前后都有空格： A B ')
    p.runs[0].font.highlight_color = WD_COLOR_INDEX.YELLOW
    p.add_run('下标').font.subscript = True
    link = OxmlElement('w:hyperlink')
    link.set(qn('w:anchor'), 'section')
    link.append(p.add_run('点击')._r)
    p._p.append(link)
    p.add_run(' $x$ 结尾')
    start = p.text.index('A')
    end = len(p.text)
    out, _ = success(doc, [edit('italic', True, start=start, end=start + 1, selected_text='A'),
                           edit('size', 17, start=end - 2, end=end, selected_text='结尾')])
    final = out.paragraphs[0]
    assert final.text == p.text
    assert [r.font.highlight_color for r in final.runs[:3]] == [WD_COLOR_INDEX.YELLOW] * 3
    assert final.runs[1].italic
    assert final.runs[3].font.subscript and not final.runs[3].italic
    assert final.hyperlinks[0].address == p.hyperlinks[0].address
    assert final.runs[-1].font.size.pt == 17


def test_edit_does_not_clear_unrelated_highlights(monkeypatch):
    from docx.enum.text import WD_COLOR_INDEX

    doc = Document()
    p = doc.add_paragraph('保留原生高亮')
    p.runs[0].font.highlight_color = WD_COLOR_INDEX.YELLOW
    writer = manual._write_inline

    def faulty_writer(run, field, value):
        writer(run, field, value)
        run.font.highlight_color = None

    monkeypatch.setattr(manual, '_write_inline', faulty_writer)
    audit, out = manual.apply_manual(save(doc), [edit('size', 14)])
    assert not out and not audit['gates']['fingerprint']


def test_object_silent_failure_must_not_pass_gate(monkeypatch):
    doc = Document()
    doc.add_table(1, 1).cell(0, 0).text = '表头'
    monkeypatch.setattr(manual, '_table', lambda *args: None)
    audit, out = manual.apply_manual(save(doc), [edit('size', 14, '@table:1')])
    assert not out and not audit['gates']['effective']


def test_stale_or_missing_selection_text_rejected():
    doc = Document()
    doc.add_paragraph('第一段')
    audit, out = manual.apply_manual(save(doc), [edit('bold', True, start=0, end=1)])
    assert not out and '选区文字' in audit['errors'][0]


def test_duplicate_same_selection_last_change_wins():
    doc = Document()
    p = doc.add_paragraph('右键操作')
    p.runs[0].italic = True
    span = dict(start=0, end=2, selected_text='右键')
    out, audit = success(doc, [edit('italic', True, **span), edit('italic', False, **span)])
    assert not out.paragraphs[0].runs[0].italic and out.paragraphs[0].runs[1].italic
    assert audit['operations'][0]['status'] == 'superseded'


def test_object_mixed_numbering_and_page_breaks():
    doc = Document()
    p = doc.add_paragraph('图像')
    p.add_run().add_picture(BytesIO(PNG))
    doc.add_picture(BytesIO(PNG), width=Cm(10))
    out, _ = success(doc, [edit('max_width_cm', 8, '@image:2')])
    assert out.inline_shapes[1].width == Cm(8)
    result, out = manual.apply_manual(save(doc), [edit('align', 'center', '@image:1')])
    assert not out and '独立' in result['errors'][0]


def test_malformed_document_returns_failure():
    audit, out = manual.apply_manual(b'not a docx', [edit('size', 13)])
    assert out is None and not audit['ok']
