from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from docx.oxml import OxmlElement

from . import workflow as wf
from .package import check_package


def report(broken=False):
    doc = Document()
    heading = doc.add_heading('1 系统设计', 1)
    if broken:
        heading._p.pPr.append(OxmlElement('w:pStyle'))
    doc.add_paragraph('本章详细介绍系统需求、架构与具体实现。')
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_xsd_rejects_duplicate_style():
    check_package(report())
    with pytest.raises(ValueError, match='XSD'):
        check_package(report(True))


def test_rule_scope():
    rules = wf.parse_local('一级标题三号黑体居中，二级标题四号黑体左对齐，正文小四宋体 1.5 倍行距')
    assert rules['1'] == dict(size=16, font='黑体', align='center')
    assert rules['0'] == dict(size=12, font='宋体', line=1.5)
    assert rules['2']['size'] == 14
    with pytest.raises(ValueError):
        wf.parse_local('随便改改')


def test_graph_and_rollback(monkeypatch):
    data = report()
    audit, output = wf.review(data, wf.DEFAULT_INSTRUCTION)
    assert audit['ok'], audit['errors']
    assert all(audit['gates'].values()) and ZipFile(BytesIO(output)).testzip() is None
    monkeypatch.setattr(wf, 'repair', lambda *a, **kw: data)
    audit, output = wf.review(data, wf.DEFAULT_INSTRUCTION)
    assert not audit['ok'] and output is None
    assert audit['attempts'] == 3 and audit['errors']


def test_topology():
    rows = [dict(id=str(i), text=t, role=l, reason='', issues=[])
            for i, (t, l) in enumerate([('1 引言',1),('背景',3),('1.2 目标',2),('1.5 异常',2),('2 方法',1)])]
    wf.topology(rows)
    assert [r['role'] for r in rows] == [1,2,2,-1,1]
    assert rows[3]['issues']


def test_model_cannot_silently_override_explicit_style(monkeypatch):
    from .agent import Rules, Style
    monkeypatch.setenv('COURSE_MODEL', 'example')
    monkeypatch.setattr(wf.Adviser, 'ask', lambda *args: Rules(body=Style(size=14, bold=True)))
    adviser = wf.Adviser()
    assert adviser.rules(wf.DEFAULT_INSTRUCTION) == wf.parse_local(wf.DEFAULT_INSTRUCTION)
    assert adviser.proposed_rules == {'0': {'size': 14, 'bold': True}}


def test_wrong_outline_and_list():
    doc = Document()
    doc.add_paragraph('第1章 实验方法', 'Heading 1')
    doc.add_paragraph('这是一整段描述实验方法、使用条件及其结果的普通正文。')._p.get_or_add_pPr().get_or_add_outlineLvl().val = 0
    doc.add_paragraph('配置系统', 'List Number')
    buf = BytesIO()
    doc.save(buf)
    audit, output = wf.review(buf.getvalue())
    assert [r['role'] for r in audit['rows']] == [1,0,0]
    assert audit['rows'][2]['kind'] == 'list'
    assert output



def test_partial_bold_and_list_survive():
    doc = Document()
    doc.add_heading('1 设计', 1)
    p = doc.add_paragraph()
    p.add_run('注意：').bold = True
    p.add_run('请核对终端显示的状态。')
    doc.add_paragraph('1. 结点属性：所有结点保存父节点引用。')
    doc.add_paragraph('2. 每个结点包含颜色信息。')
    buf = BytesIO()
    doc.save(buf)
    audit, output = wf.review(buf.getvalue())
    assert output
    assert [r['role'] for r in audit['rows']] == [1,0,0,0]
    assert [r['kind'] for r in audit['rows'][1:]] == ['body','list','list']
    assert audit['rows'][1]['structure']['partial_bold']
    assert Document(BytesIO(output)).paragraphs[1].runs[0].bold is True


def test_mixed_script_gate():
    doc = Document()
    p = doc.add_paragraph('中英文混排 API')
    doc.styles['Normal'].font.name = 'Arial'
    from docx.oxml.ns import qn
    doc.styles['Normal'].element.rPr.rFonts.set(qn('w:eastAsia'), '宋体')
    buf = BytesIO()
    doc.save(buf)
    raw = buf.getvalue()
    candidate = wf.repair(raw, {'00000001': 0}, {'0': {'font': '宋体'}})
    assert set(wf.scan(Document(BytesIO(candidate)))[0]['runs'][0]['fonts']) == {'宋体'}


def test_retries_with_bad_fingerprint_even_without_details(monkeypatch):
    monkeypatch.setattr(wf, 'verify', lambda *a, **kw: dict(fingerprint=False, effective=True, errors=[]))
    audit, output = wf.review(report())
    assert not output and not audit['ok'] and audit['attempts'] == 3



def test_numbering_conflict_does_not_cascade():
    rows = [dict(text=t, role=l, issues=[], score=.8) for t,l in [
        ('1 第一部分',1), ('2.1 引言',2), ('2.2 设计',2), ('3 测试',1), ('3.1 用例',2)]]
    wf.topology(rows)
    assert [r['role'] for r in rows] == [1,2,2,1,2]
    assert rows[0]['issues']


def test_mismatched_child_requires_evidence():
    rows = [dict(text=t, role=l, issues=[]) for t,l in [('1 第一部分',1),('7.3 孤立',2),('2 下一部分',1)]]
    wf.topology(rows)
    assert [r['role'] for r in rows] == [1,-1,1]



def test_review_decision_reapplied_to_original():
    original = report()
    audit, _ = wf.review(original)
    key = audit['rows'][1]['id']
    corrected, output = wf.review(original, overrides={key: 2})
    assert output and corrected['rows'][1]['reason'] == '人工复核'
    assert wf.scan(Document(BytesIO(output)))[1]['level'] == 2
    assert corrected['input_sha256'] == audit['input_sha256']
    for bad in ({key: 4}, {key: True}, {'12345678': 2}, {key: 3}):
        audit, output = wf.review(original, overrides=bad)
        assert not output and audit['errors']

