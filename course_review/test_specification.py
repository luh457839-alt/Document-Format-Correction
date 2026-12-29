from io import BytesIO
import json

import pytest
from docx import Document
from docx.shared import Pt

from .agent import DEFAULT_INSTRUCTION, parse_local
from .specification import resolve


def _save(doc):
    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def _sample():
    doc = Document()
    doc.add_paragraph('研究文本示例（小二，黑体，居中）')
    doc.add_paragraph('学    生：张三（小四，仿宋体，居中）')
    doc.add_paragraph('指导老师：李四（小四，仿宋体，居中）')
    doc.add_paragraph('实验室：保密名称（宋体，五号）')
    doc.add_paragraph('一、项目背景')
    doc.add_paragraph('项目实际内容保密。（按论文正文格式排版，小四宋体，下同）')
    doc.add_paragraph('1.示例主题（一级标题下面子标题，三号黑体1. 2. 3.）')
    doc.add_paragraph('（1）采集数据（序号用（1）、（2）…正文排版，宋体小四）')
    return _save(doc)


def test_template_cascade():
    result = resolve('正文改为四号仿宋，首行缩进两个字符，三级标题使用连续编号', _sample(), None)
    rules = result['rules']
    assert rules['title']['size'] == 18
    assert rules['student']['font'] == '仿宋'
    assert rules['teacher']['align'] == 'center'
    assert rules['0']['size'] == 14 and rules['0']['indent'] == 28
    assert result['template_rules']['0']['size'] == 12
    assert rules['2']['size'] == 16 and rules['2']['font'] == '黑体'
    assert rules['list']['size'] == 14
    assert result['template_rules']['list']['size'] == 12
    assert result['custom'] == {'custom_1': '实验室'}
    assert result['numbering'] == {'1': 'chinese', '2': 'arabic', '3': 'decimal'}
    assert result['sources']['0']['size'] == '用户指令'
    assert any(c['target'] == '0' and c['field'] == 'size' for c in result['conflicts'])
    assert result['warnings']


def test_verified_model_supplements_and_disagreement():
    doc = Document()
    doc.add_paragraph('摘要宋体排在正中')

    class Fake:
        def ask(self, schema, prompt, data):
            assert '排在正中' in data['template']['abstract'][0]
            return schema(items=[
                dict(origin='template', target='abstract', align='center', font='黑体'),
                dict(origin='user', target='0', line=1.5, size=18, bold=True),
                dict(origin='user', target='3', numbering='decimal'),
            ])

    result = resolve('正文小四行距一点五倍', _save(doc), Fake())
    assert result['rules']['abstract'] == dict(align='center', font='宋体')
    assert result['rules']['0'] == dict(size=12, font='宋体', line=1.5)
    assert '模型' in result['sources']['0']['line']
    assert '模型' in result['sources']['abstract']['align']
    assert result['sources']['3']['size'] == '默认规范'
    assert result['numbering'] == {}
    assert len(result['warnings']) >= 4


def test_table_and_code_samples():
    from docx.enum.style import WD_STYLE_TYPE
    doc = Document()
    code = doc.styles.add_style('Code Block', WD_STYLE_TYPE.PARAGRAPH)
    code.font.name = 'Consolas'
    code.font.size = Pt(10)
    doc.add_paragraph('print(12)', code)
    table = doc.add_table(rows=2, cols=1)
    table.cell(0, 0).paragraphs[0].add_run('项目').bold = True
    table.cell(1, 0).paragraphs[0].add_run('编号').font.size = Pt(9)
    result = resolve('', _save(doc), None)
    assert result['rules']['code']['font'] == 'Consolas'
    assert result['rules']['code']['size'] == 10
    assert result['rules']['table']['size'] == 9
    assert result['rules']['table']['header_bold'] is True


def test_missing_template_and_numbering_scope():
    with pytest.raises(ValueError):
        resolve('', _save(Document()), None)
    result = resolve('一级标题和二级标题居中，三级标题不编号', None, None)
    assert result['numbering'] == {'3': 'none'}
    assert result['rules'] == {'1': {'align': 'center'}, '2': {'align': 'center'}}


def test_tabular_template_and_custom_role_override():
    doc = Document()
    cover = doc.add_table(rows=2, cols=2)
    cover.cell(0, 0).text = '专业班级：'
    cover.cell(1, 0).text = '完成日期：'
    spec = doc.add_table(rows=1, cols=2)
    spec.cell(0, 0).text = '一级标题'
    spec.cell(0, 1).text = '小二号黑体，居中，编号采用第一章'
    result = resolve('专业班级楷体，一级标题不编号', _save(doc), None)
    assert result['rules']['custom_1']['font'] == '楷体'
    assert result['rules']['1']['size'] == 18
    assert result['template_numbering']['1'] == 'chapter'
    assert result['numbering']['1'] == 'none'
    assert 'table' not in result['rules']


def test_example_and_written_rule():
    doc = Document()
    doc.styles['Heading 2'].font.size = Pt(18)
    doc.add_heading('章节示例', 2)
    doc.add_paragraph('二级标题用小四号宋体，居中')
    doc.add_paragraph('普通段落文字').runs[0].font.size = Pt(13)
    result = resolve('', _save(doc), None)
    assert result['rules']['0']['size'] == 13
    assert result['rules']['2']['size'] == 12
    assert result['numbering'] == {}
    assert '模板说明' in result['sources']['2']['size']


def test_default_and_explicit_only():
    assert resolve('', None, None)['rules'] == parse_local(DEFAULT_INSTRUCTION)
    assert resolve('正文宋体', None, None)['rules'] == {'0': {'font': '宋体'}}
    result = resolve('三级标题使用连续编号', None, None)
    assert result['numbering'] == {'3': 'decimal'} and result['rules'] == {}
    with pytest.raises(ValueError):
        resolve('随便改改', None, None)


def test_object_scopes():
    text = ('图题五号宋体居中置于图下，表题五号黑体居中置于表上，公式居中且编号右对齐，'
            '图片居中最大宽度12厘米且不超过页面可用宽度，表格小五宋体表头加粗，代码使用Consolas 10pt')
    rules = resolve(text, None, None)['rules']
    assert rules['caption']['position'] == 'below'
    assert rules['table_caption']['position'] == 'above'
    assert rules['formula'] == dict(align='center', number_align='right')
    assert rules['table'] == dict(font='宋体', size=9, header_bold=True)
    assert rules['image'] == dict(align='center', max_width_cm=12, fit_page=True)
    assert rules['code'] == dict(font='Consolas', size=10)


def test_compressed_model_input_and_priority():
    class Fake:
        def ask(self, schema, prompt, data):
            raw = json.dumps(data, ensure_ascii=False)
            assert '保密' not in raw and '张三' not in raw and '李四' not in raw
            assert '宋体' in raw
            return schema()

    result = resolve('一级标题居中', _sample(), Fake())
    assert result['rules']['1']['align'] == 'center'
    assert result['template_rules']['0']['size'] == 12


def test_exemplar_without_number_and_explicit_override():
    doc = Document()
    doc.add_paragraph('正文（小四宋体）')
    doc.add_paragraph('一级标题（小二黑体居中）')
    doc.add_paragraph('二级标题（四号黑体）')
    result = resolve('一级标题不加粗', _save(doc), None)
    assert result['numbering'] == {}
    assert result['template_rules']['0'] == {'size': 12, 'font': '宋体'}
    assert result['rules']['1']['bold'] is False
    assert 'bold' not in result['template_rules']['1']
