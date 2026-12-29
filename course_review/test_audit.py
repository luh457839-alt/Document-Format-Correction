from io import BytesIO

import pytest
from docx import Document
from docx.shared import Pt
from docx.oxml.ns import qn

from .workflow import review
from .perception import scan


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('COURSE_CHECKPOINT_DB', str(tmp_path/'checks.sqlite'))


def fixture():
    doc = Document()
    doc.add_paragraph('1 系统设计')
    doc.add_paragraph('1.1 输入与输出')
    doc.add_paragraph('这是需要修改字体和字号的正文。')
    for p in doc.paragraphs:
        p.runs[0].font.name = 'Arial'
        p.runs[0]._r.rPr.rFonts.set(qn('w:eastAsia'), '楷体')
        p.runs[0].font.size = Pt(10)
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


def find(audit, key, field):
    return next(op for op in audit['operations'] if op['target'] == key and op['field'] == field)


def test_hybrid_approval_and_rollback():
    data = fixture()
    audit, candidate = review(data, mode='hybrid', interactive=True)
    assert audit['ok'] and audit['status'] == 'partial', audit['errors']
    parent, child, body = audit['rows']
    head = find(audit, parent['id'], 'role')
    assert head['status']=='pending' and head['risk']=='medium'
    assert head['id'] in find(audit, child['id'], 'role')['depends_on']
    assert find(audit, body['id'], 'font')['verified']
    rows = scan(Document(BytesIO(candidate)))
    assert [r['level'] for r in rows]==[0,0,0]
    assert rows[0]['size']==10 and rows[2]['size']==12
    approves = {item['id']:'approve' for item in audit['operations']}
    accepted, output = review(data, mode='hybrid', resume_id=audit['resume_id'], decisions=approves)
    assert accepted['status']=='completed' and accepted['reused'], accepted['errors']
    assert [r['level'] for r in scan(Document(BytesIO(output)))]==[1,2,0]
    approves[head['id']]='reject'
    approves[find(audit, body['id'],'size')['id']]='reject'
    result, output = review(data, mode='hybrid', resume_id=accepted['resume_id'], decisions=approves)
    assert result['ok'],result['errors']
    rows = scan(Document(BytesIO(output)))
    assert [r['level'] for r in rows]==[0,0,0]
    assert rows[2]['font']=='宋体' and rows[2]['size']==10
    assert find(result,child['id'],'role')['status']=='blocked'
    assert find(result,body['id'],'size')['actual']==10
    rejected = dict.fromkeys(approves,'reject')
    audit, output = review(data, mode='hybrid', resume_id=accepted['resume_id'], decisions=rejected)
    assert output==data and all(op['status']=='rejected' for op in audit['operations'])


def test_review_modes_manual_override_and_spurious_operation():
    raw = fixture()
    first, output = review(raw,mode='inspect',interactive=True)
    assert output==raw and first['status']=='inspected'
    assert all(op['status']=='proposed' for op in first['operations'])
    audit, output = review(raw, mode='preapprove',resume_id=first['resume_id'])
    assert output==raw and audit['approval_count']>0
    body = audit['rows'][-1]['id']
    action = find(audit,body,'size')
    audit, output = review(raw, mode='preapprove',resume_id=first['resume_id'],decisions={action['id']:'approve'})
    assert audit['ok'], audit['errors']
    r = scan(Document(BytesIO(output)))[2]
    assert r['font']!='宋体' and r['size']==12
    audit, output = review(raw, mode='auto',edits={body:{'size':17, 'align':'right'}})
    assert audit['ok'], audit['errors']
    r = scan(Document(BytesIO(output)))[2]
    assert (r['size'],r['align'])==(17,'right')
    assert find(audit,body,'size')['source']=='人工指定'
    assert not review(raw,mode='auto',edits={body:{'xml':'<p/>'}})[1]
    assert not review(raw,mode='auto',decisions={'invented':'approve'})[1]


def test_auto_blocks_high_risk_even_when_model_guesses_title(monkeypatch):
    from . import workflow as wf
    monkeypatch.setenv('COURSE_MODEL','test')
    monkeypatch.setattr(wf.Adviser,'rules',lambda self,t: wf.parse_local(t))
    monkeypatch.setattr(wf.Adviser,'classify',lambda self,items: {w['id']:1 for w in items})
    d=Document()
    d.add_paragraph('其他处理方式')
    d.add_paragraph('图形数据将被压缩存储。')
    b=BytesIO()
    d.save(b)
    audit,output=review(b.getvalue(),use_model=True,mode='auto')
    assert output,audit['errors']
    op=find(audit,audit['rows'][0]['id'],'role')
    assert op['risk']=='high' and op['status']=='pending'
    assert scan(Document(BytesIO(output)))[0]['level']==0



def test_change_of_role_invalidates_dependent_votes():
    raw = fixture()
    first, _ = review(raw, mode='hybrid', interactive=True)
    head, child, _ = first['rows']
    votes = {op['id']:'approve' for op in first['operations']}
    audit, output = review(raw, mode='hybrid', decisions=votes, overrides={head['id']:0},
                           resume_id=first['resume_id'])
    assert output and audit['invalidated']
    assert find(first,head['id'],'role')['id'] in audit['invalidated']
    assert scan(Document(BytesIO(output)))[0]['level']==0
    assert not any(op['target']==head['id'] and op['field']=='numbering' for op in audit['operations'])


def test_malformed_model_result_is_deferred(monkeypatch):
    from . import workflow as wf
    monkeypatch.setenv('COURSE_MODEL','synthetic-test')
    monkeypatch.setattr(wf.Adviser, 'rules', lambda self,text: wf.parse_local(text))
    monkeypatch.setattr(wf.Adviser, 'classify', lambda self,items: {items[0]['id']: 9, 'unknown': 1})
    doc=Document()
    doc.add_paragraph('调整建议')
    doc.add_paragraph('以下正文可以独立完成格式修正。').runs[0].font.size=Pt(8)
    raw = BytesIO()
    doc.save(raw)
    audit, output = review(raw.getvalue(), use_model=True, mode='hybrid')
    assert output and audit['status']=='partial' and audit['warnings']
    assert audit['rows'][0]['manual_review'] and audit['rows'][0]['applied_role']==0
    assert scan(Document(BytesIO(output)))[-1]['size']==12


def test_unresolved_position_remains_blocked():
    doc = Document()
    doc.add_paragraph('图 2 不确定的题注')
    raw = BytesIO()
    doc.save(raw)
    initial, output = review(raw.getvalue(), '图题置于图下', mode='auto')
    op = initial['operations'][0]
    assert op['risk']=='high' and op['status']=='pending' and output == raw.getvalue()
    final, output = review(raw.getvalue(), '图题置于图下', mode='auto',decisions={op['id']:'approve'})
    assert final['special_pending'] and final['operations'][0]['status']=='blocked'
    assert output==raw.getvalue()


def test_explicit_edit_records_template_exception():
    from .test_specification import _sample
    raw = fixture()
    audit, output = review(raw, template=_sample(),mode='auto',edits={'00000003':{'size':18}})
    assert output and audit['template_compliance']=='存在偏离'
    assert any(c['target']=='00000003' and c['field']=='size' and c['user']==18 for c in audit['conflicts'])



def test_default_is_hybrid_and_operations_scoped_to_input():
    raw = fixture()
    a, _ = review(raw)
    assert a['mode']=='hybrid'
    modified = Document(BytesIO(raw))
    modified.paragraphs[2].add_run('修改内容。')
    buf=BytesIO()
    modified.save(buf)
    votes={a['operations'][0]['id']:'approve'}
    assert not review(buf.getvalue(),decisions=votes)[1]


def test_special_objects_preapproval_and_undo():
    from pathlib import Path
    source = Path(__file__).with_name('experiments')/'v2-template'/'模拟报告原件.docx'
    data=source.read_bytes()
    text='表格居中小五宋体表头加粗，代码Consolas五号，图片居中最大宽度12厘米，公式居中且编号右对齐'
    audit,out=review(data,text,mode='preapprove',interactive=True)
    assert data==out
    obj=[op for op in audit['operations'] if op['target'].startswith('@')]
    assert {op['target'] for op in obj}=={'@table','@image','@code','@formula'}
    votes=dict.fromkeys((op['id'] for op in obj),'approve')
    for op in obj:
        if op['target']=='@image' and op['field']=='max_width_cm':
            votes[op['id']]='reject'
    accepted,output=review(data,text,mode='preapprove',resume_id=audit['resume_id'],decisions=votes)
    doc=Document(BytesIO(output))
    assert doc.inline_shapes[0].width.cm==16
    assert doc.tables[0].cell(1,0).paragraphs[0].runs[0].font.size.pt==9
    assert all(op['verified'] for op in accepted['operations'] if op['status']=='applied')



def test_demoting_numbered_heading_retires_old_number_and_approvals():
    from .test_incremental import numbered
    raw = numbered()
    args = dict(instruction='三级标题连续编号，正文小四宋体', mode='hybrid')
    first, _ = review(raw,interactive=True, **args)
    key=first['rows'][-1]['id']
    numbered_audit, doc=review(raw, resume_id=first['resume_id'],numbers={key:'1.1.4'},**args)
    assert Document(BytesIO(doc)).paragraphs[-1].text.startswith('1.1.4 ')
    vote={find(numbered_audit,key,'numbering')['id']:'approve'}
    demoted, doc=review(raw, resume_id=numbered_audit['resume_id'],overrides={key:0},
                        numbers={key:'1.1.4'},decisions=vote,**args)
    assert doc and demoted['invalidated'] and key not in demoted['numbers']
    assert Document(BytesIO(doc)).paragraphs[-1].text=='扩展'


def test_number_cannot_be_applied_while_sibling_roles_are_unapproved():
    doc=Document()
    for text in ['1.1.1 校验','异常处置','1.1.3 保存']:
        doc.add_paragraph(text)
    stream=BytesIO()
    doc.save(stream)
    data=stream.getvalue()
    args=dict(instruction='三级标题使用多级编号',mode='hybrid')
    a,_=review(data,interactive=True,**args)
    middle=a['rows'][1]['id']
    votes={op['id']:'approve' for op in a['operations'] if op['target']==middle}
    b,out=review(data,resume_id=a['resume_id'],decisions=votes,**args)
    assert out and find(b,middle,'numbering')['status']=='blocked'
    assert Document(BytesIO(out)).paragraphs[1].text=='异常处置'
