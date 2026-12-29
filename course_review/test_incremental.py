from io import BytesIO

from docx import Document
from docx.shared import Pt
import pytest

from . import workflow as wf
from .agent import DEFAULT_INSTRUCTION


def save(doc):
    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def numbered():
    doc = Document()
    doc.add_heading('1 设计', 1)
    doc.add_heading('1.1 模块', 2)
    doc.add_heading('1.1.1 读入', 3)
    doc.add_heading('校验', 3)
    doc.add_paragraph('原始输入校验通过后方可入库。')
    doc.add_heading('1.1.3 保存', 3)
    doc.add_heading('扩展', 3)
    return save(doc)


def test_safe_number_recovery_and_resume(monkeypatch, tmp_path):
    monkeypatch.setenv('COURSE_CHECKPOINT_DB', str(tmp_path/'review.db'))
    data = numbered()
    instruction = '正文小四宋体，三级标题小四黑体，三级标题使用连续编号'
    first, repaired = wf.review(data, instruction, interactive=True, mode='auto')
    assert first['status'] == 'partial', first
    assert first['gates'] == dict(schema=True, fingerprint=True, effective=True)
    assert Document(BytesIO(repaired)).paragraphs[3].text == '1.1.2 校验'
    assert Document(BytesIO(repaired)).paragraphs[-1].text == '扩展'
    key = first['rows'][-1]['id']
    assert any(p['id'] == key and p['field']=='numbering' for p in first['pending'])
    resume_id = first['resume_id']
    monkeypatch.setattr(wf, '_diagnose', lambda *args: pytest.fail('应复用诊断'))
    audit, final = wf.review(data, instruction, mode='auto', resume_id=resume_id, numbers={key:'1.1.4'})
    assert audit['status'] == 'completed', audit
    assert audit['reused'] and audit['calls'] == 0
    assert Document(BytesIO(final)).paragraphs[-1].text == '1.1.4 扩展'
    assert not wf.review(data, '正文四号', resume_id=resume_id)[1]
    assert not wf.review(data, instruction, resume_id=resume_id, numbers={key:'其他文字'})[1]


def test_unchanged_is_byte_identical():
    doc = Document()
    doc.add_paragraph('这里是合规的正文。').runs[0].font.size = Pt(12)
    raw = save(doc)
    audit, out = wf.review(raw, '正文小四')
    assert audit['status'] == 'unchanged' and raw == out


def test_no_guess_for_ambiguous_or_lone_fragment():
    doc = Document()
    doc.add_paragraph('其他事项')
    raw = save(doc)
    audit, out = wf.review(raw)
    assert audit['status'] == 'waiting' and out == raw and audit['pending']


def test_list_protection_and_heading_scope():
    doc = Document()
    doc.add_paragraph('（1）启动设备')
    doc.add_paragraph('确认参数', 'List Number')
    doc.add_paragraph('普通正文。')
    for p in doc.paragraphs:
        p.paragraph_format.first_line_indent = Pt(14)
        p.runs[0].font.size = Pt(9)
    audit, out = wf.review(save(doc), '正文小四宋体首行缩进2字符')
    assert audit['ok'], audit['errors']
    result = Document(BytesIO(out))
    assert [p.paragraph_format.first_line_indent.pt for p in result.paragraphs] == [14,14,24]
    assert result.paragraphs[1].style.name == 'List Number'
    assert [r['size'] for r in wf.scan(result)] == [12]*3


def test_online_resume_skips_model(monkeypatch,tmp_path):
    monkeypatch.setenv('COURSE_CHECKPOINT_DB', str(tmp_path/'online.db'))
    monkeypatch.setenv('COURSE_MODEL','contract-test')
    def prepare(self, text):
        self.calls += 1
        return wf.parse_local(text)
    def classify(self, items):
        self.calls += 1
        return {item['id']:-2 for item in items}
    monkeypatch.setattr(wf.Adviser,'rules',prepare)
    monkeypatch.setattr(wf.Adviser,'classify',classify)
    doc = Document()
    doc.add_heading('1 研究背景',1)
    doc.add_paragraph('数据来源')
    doc.add_paragraph('所有观测均来自自建数据集。')
    data = save(doc)
    initial, out = wf.review(data, DEFAULT_INSTRUCTION, use_model=True, interactive=True)
    assert out and initial['calls'] == 2 and initial['status'] == 'partial', initial
    choice = {initial['rows'][1]['id']:2}
    audit, final = wf.review(data, DEFAULT_INSTRUCTION, use_model=True, resume_id=initial['resume_id'], overrides=choice)
    assert final and audit['calls'] == 0 and audit['reused']
    assert audit['rows'][1]['role'] == 2
    assert audit['input_sha256'] == initial['input_sha256']



def test_contradictory_parent_keeps_sure_format():
    doc = Document()
    doc.add_heading('1 设计', 1)
    doc.add_heading('8.3 实验过程', 2)
    audit, output = wf.review(save(doc), '二级标题小四仿宋，二级标题多级编号')
    assert audit['status'] == 'partial'
    assert any(p['field'] == 'numbering' for p in audit['pending'])
    row = wf.scan(Document(BytesIO(output)))[1]
    assert row['text'] == '8.3 实验过程' and row['font'] == '仿宋'


def test_mislabeled_or_missing_number_does_not_erase_text():
    doc = Document()
    doc.add_heading('1 原理', 1)
    raw = save(doc)
    audit, out = wf.review(raw, '一级标题不编号')
    assert audit['pending'] and Document(BytesIO(out)).paragraphs[0].text == '1 原理'


def test_list_inherits_body_font_and_preserves_indent():
    from .test_specification import _sample
    doc = Document()
    doc.add_paragraph('检查设备', 'List Number')
    audit, out = wf.review(save(doc),'正文四号仿宋首行缩进2字符',template=_sample())
    assert audit['ok'] and audit['conflicts']
    row = wf.scan(Document(BytesIO(out)))[0]
    assert row['font']=='仿宋' and row['size']==14 and row['numbered']
    assert 'indent' not in audit['rows'][0]['allowed']


def test_explicit_clear_bold_applies_to_body_emphasis():
    doc = Document()
    p = doc.add_paragraph('注意：')
    p.runs[0].bold = True
    p.add_run('保留场景。')
    raw = save(doc)
    audit, out = wf.review(raw, '正文五号宋体取消加粗', mode='auto')
    assert audit['ok'] and not wf.scan(Document(BytesIO(out)))[0]['bold']


def test_declared_list_design_wins_over_general_user_style():
    from .test_specification import _sample
    doc = Document()
    doc.add_paragraph('检查设备', 'List Number')
    audit, out = wf.review(save(doc),'正文四号仿宋，列表五号黑体',template=_sample())
    row = wf.scan(Document(BytesIO(out)))[0]
    assert row['font'] == '黑体' and row['size']==10.5 and row['numbered']


def test_list_with_ambiguous_prefix_and_hidden_roles():
    doc = Document()
    doc.add_paragraph('1. 监测频率')
    doc.add_paragraph('2. 采样设备')
    doc.add_paragraph('3. 电池电量')
    audit, out = wf.review(save(doc), '正文小四仿宋')
    assert not any(r['role']>0 for r in audit['rows'])
    assert all(r['kind']=='list' or r.get('manual_review') for r in audit['rows'])



def test_three_heading_excerpt_and_competing_sentence():
    for content, expected in [('异常样本处置','1.1.2 异常样本处置'), ('该条件成立。','该条件成立。')]:
        doc = Document()
        for title in ('1.1.1 有效记录判定', content, '1.1.3 数据完整性检查'):
            doc.add_paragraph(title)
        audit, output = wf.review(save(doc),'三级标题连续编号，三级标题黑体，正文宋体',mode='auto')
        assert audit['ok'] and Document(BytesIO(output)).paragraphs[1].text == expected
        if content == '异常样本处置':
            assert [r['role'] for r in audit['rows']] == [3,3,3]


def test_single_short_text_still_pending_after_unsubstantiated_guess(monkeypatch):
    monkeypatch.setenv('COURSE_MODEL', 'test')
    monkeypatch.setattr(wf.Adviser, 'rules', lambda self,t: wf.parse_local(t))
    monkeypatch.setattr(wf.Adviser, 'classify', lambda self,items: {w['id']: 2 for w in items})
    doc = Document()
    doc.add_paragraph('异常样本处置')
    raw = save(doc)
    audit, out = wf.review(raw, use_model=True)
    assert audit['status']=='waiting' and out == raw


def test_safe_repair_does_not_accept_wrong_manual_parent():
    doc = Document()
    doc.add_heading('1 绪论', 1)
    doc.add_heading('1.1 实验', 2)
    doc.add_heading('分类', 3)
    raw = save(doc)
    audit, output = wf.review(raw,'三级标题连续编号',numbers={'00000003': '5.8.9'})
    assert not output and not audit['ok']
