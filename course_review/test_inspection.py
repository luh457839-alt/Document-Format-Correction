from base64 import b64decode
from io import BytesIO
import json

from docx import Document
from docx.shared import Pt
import pytest

from . import inspection
from .comparison import compare


PNG = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')


def pack(doc):
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


def inspect(doc, instruction, kind='all', ids=(), template=None, online=False):
    result = inspection.inspect_document(pack(doc), instruction, template, online, dict(type=kind, ids=list(ids)))
    json.dumps(result, allow_nan=False)
    return result


def test_body_font_size_only_and_selection():
    doc = Document()
    doc.add_heading('1 项目背景', 1)
    p = doc.add_paragraph('这是正文。')
    p.runs[0].font.size = Pt(10)
    doc.add_heading('2 方案', 1)
    doc.add_paragraph('另一章的正文。')
    audit = inspect(doc, '检查正文是否为小四宋体', 'chapter', ['00000001'])
    assert audit['ok'] and audit['rules'] == {'0': {'size': 12, 'font': '宋体'}}
    assert {r['id'] for r in audit['findings']} == {'00000002'}
    assert any(r['field'] == 'size' and r['actual'] == 10 and r['expected'] == 12 and
               r['severity'] == 'red' for r in audit['findings'])
    result = inspect(doc, '检查是否为小四号', 'selection', ['00000004'])
    assert {r['id'] for r in result['findings']} == {'00000004'}


def test_toc_outline_and_pseudo_heading():
    doc = Document()
    doc.add_paragraph('目录')
    doc.add_paragraph('1 不存在的主题\t2')
    doc.add_heading('1 绪论', 1)
    doc.add_heading('1.1.1 实验', 3)
    doc.add_heading('1.1.3 小结', 3)
    doc.add_paragraph('2 方法').runs[0].bold = True
    doc.add_paragraph('说明具体的方法。')
    audit = inspect(doc, '检查目录与正文标题一致性、伪标题、编号连续性及跳级')
    assert audit['ok']
    assert {'toc', 'role', 'numbering'} <= {f['field'] for f in audit['findings']}
    assert any(f['id'] == '00000006' and f['severity'] == 'yellow' for f in audit['findings'])


def test_caption_presence_position_numbering_references():
    doc = Document()
    doc.add_paragraph('图1 流程')
    doc.add_picture(BytesIO(PNG))
    doc.add_paragraph('正文参见图1。')
    doc.add_picture(BytesIO(PNG))
    doc.add_paragraph('图3 结构')
    doc.add_table(1, 1).cell(0, 0).text = '示例'
    audit = inspect(doc, '检查图表是否都有题注、编号连续且被引用，图题在图下，表题在表上')
    ids = {row['id'] for row in compare(pack(doc), pack(doc))}
    assert all(r['id'] in ids for r in audit['findings'])
    assert {'position', 'caption', 'numbering', 'reference'} <= {f['field'] for f in audit['findings']}
    assert any(r['id'] == '@table:1' and r['field'] == 'caption' for r in audit['findings'])
    audit = inspect(doc, '检查题注和引用', 'tables')
    assert {r['id'] for r in audit['findings']} == {'@table:1'}


def test_bibliography_check():
    doc = Document()
    doc.add_paragraph('正文引用见[1]及[2]。')
    doc.add_heading('参考文献', 1)
    doc.add_paragraph('[1] 某作者. 书名[M]. 2021.')
    doc.add_paragraph('[3] 另一条')
    audit = inspect(doc, '检查参考文献编号连续性、引用和格式，参考文献五号')
    assert {'numbering', 'reference', 'size'} <= {r['field'] for r in audit['findings']}
    assert audit['rules']['reference']['size'] == 10.5


@pytest.mark.parametrize('text', ['帮我润色文章', '检查错别字，并分析观点是否正确', '改写正文并总结内容'])
def test_reject_out_of_scope_without_model(text, monkeypatch):
    monkeypatch.setattr(inspection, 'Adviser', lambda: pytest.fail('禁止模型调用'))
    doc = Document()
    doc.add_paragraph('原文。')
    audit = inspect(doc, text, online=True)
    assert not audit['ok'] and audit['unsupported'] and audit['calls'] == 0


def test_insufficient_standard_and_invalid_scope():
    doc = Document()
    doc.add_paragraph('通知。')
    audit = inspect(doc, '是否符合公文格式规范')
    assert audit['unsupported'] and '通过' not in audit['summary']
    for kind, ids in [('invalid', []), ('selection', []), ('selection', ['unknown']), ('chapter', ['00000001'])]:
        assert not inspect(doc, '检查格式', kind, ids)['ok']


def test_template_only_and_model_intent(monkeypatch):
    doc = Document()
    doc.add_paragraph('用户实际正文内容绝不能拿去做通用内容评估。')
    template = Document()
    template.add_paragraph('正文五号楷体')
    audit = inspect(doc, '按模板检查格式', template=pack(template))
    assert audit['rules']['0']['font'] == '楷体' and audit['findings']

    class Adviser:
        provider = model = 'test'
        tokens, calls = 0, 0

        def ask(self, schema, prompt, data):
            self.calls += 1
            assert '实际正文' not in json.dumps(data, ensure_ascii=False)
            return schema(checks=['outline'])

    monkeypatch.setattr(inspection, 'Adviser', Adviser)
    audit = inspect(doc, '检查章节关系', online=True)
    assert audit['ok'] and audit['calls'] == 1 and audit['provider'] == 'test'


def test_wrong_scope_rejected_before_adviser(monkeypatch):
    monkeypatch.setattr(inspection, 'Adviser', lambda: pytest.fail('未授权内容发送'))
    doc = Document()
    doc.add_heading('第一章 计划', 1)
    doc.add_heading('第二章 实施', 1)
    result = inspect(doc, '检查标题', 'chapter', ['00000001', '00000002'], online=True)
    assert not result['ok'] and result['calls'] == 0


def test_different_numbering_systems_and_chapter_coverage():
    doc = Document()
    for i in ['一', '二']:
        doc.add_heading(i + '、第一层', 1)
        doc.add_heading('1.第二层', 2)
        doc.add_heading('2.第二层', 2)
    audit = inspect(doc, '检查标题的编号是否连续')
    assert audit['ok'] and not audit['findings']
    audit = inspect(doc, '检查是否居中', 'headings')
    assert len(audit['findings']) == 6


def test_body_list_and_inline_equation_exceptions():
    doc = Document()
    doc.add_paragraph('题目', 'Title')
    p = doc.add_paragraph('正文公式：')
    p.runs[0].font.size = Pt(12)
    p.add_run('$n^2$').font.size = Pt(9)
    doc.add_paragraph('步骤', 'List Number').runs[0].font.size = Pt(10)
    audit = inspect(doc, '检查正文是否为小四')
    assert [(f['id'], f['field']) for f in audit['findings']] == [('00000003', 'size')]


def test_caption_reference_and_consistency():
    doc = Document()
    doc.add_picture(BytesIO(PNG))
    doc.add_paragraph('图 1-1 测试结果')
    doc.add_paragraph('图 1-1 显示各轮耗时。')
    doc.add_paragraph('更多结果见图1-2。')
    audit = inspect(doc, '检查图片题注与正文引用')
    assert [(r['id'], r['field']) for r in audit['findings']] == [('00000003', 'reference')]


def test_missing_standard_reports_limited_scope():
    doc = Document()
    doc.add_paragraph('正文示例。')
    result = inspect(doc, '请审核是否符合GB/T 9704公文格式')
    assert result['unsupported'] and '通过' not in result['summary']


def test_user_examples_do_not_invent_format_rules():
    doc = Document()
    doc.add_picture(BytesIO(PNG))
    doc.add_paragraph('图1 结果')
    result = inspect(doc, '检查图表是否都有题注，编号和引用是否对应')
    assert result['ok'] and not result['unsupported']
    assert result['rules'] == {} and [r['field'] for r in result['findings']] == ['reference']
    result = inspect(doc, '检查正文是否为小四宋体，行距是否为 1.5 倍')
    assert result['rules'] == {'0': dict(font='宋体', size=12, line=1.5)}
