import unittest
from io import BytesIO

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

from course_review.perception import features, scan


class PerceptionTest(unittest.TestCase):
    def test_unstyled_code(self):
        doc = Document()
        doc.add_paragraph('数据结构如下。')
        for line in ['struct foo {', '    int id;', '    char name[80];', '};',
                     'typedef struct', '{', 'int n;', '} Example;',
                     'int main() {\n printf("}");\n return 0;\n}',
                     'struct Example {\n int n;\n};']:
            doc.add_paragraph(line)
        doc.add_paragraph('集合 S = {1, 2, 3}。')
        doc.add_paragraph('struct unfinished {')
        doc.add_heading('2 结束语', 1)
        rows = scan(doc)
        self.assertEqual(len(rows), len(doc.paragraphs))
        self.assertEqual([r['text'] for r in rows if not r['code']], [
            '数据结构如下。', '集合 S = {1, 2, 3}。', 'struct unfinished {', '2 结束语'])

    def test_manual_toc(self):
        doc = Document()
        for line in ['目 录', '第一章 绪论\t1', '1.1 需求分析………3', '1.2 功能测试  5',
                     '参考文献.....12', '2.1 详细设计 8', '第一章 绪论', '测试版本 2', '实验记录 2026']:
            doc.add_paragraph(line)
        rows = features(scan(doc))
        self.assertEqual([r['toc'] for r in rows], [True] * 6 + [False] * 3)
        self.assertEqual([r['id'] for r in rows], [r['id'] for r in scan(doc, shallow=True)])

    def test_fonts_in_mixed_run(self):
        doc = Document()
        p = doc.add_paragraph('Python中文')
        r = p.runs[0]
        r.font.name = 'Arial'
        r._r.rPr.rFonts.set(qn('w:eastAsia'), '黑体')
        r = p.add_run('汉字汉字汉字')
        r.font.name = 'Arial'
        r._r.rPr.rFonts.set(qn('w:eastAsia'), '黑体')
        row, = scan(doc)
        self.assertEqual(row['font'], '黑体')
        self.assertEqual(row['runs'][0]['font'], 'Arial')
        self.assertEqual(set(row['runs'][0]['fonts']), {'Arial', '黑体'})

    def test_no_default_styles_and_empty_runs(self):
        doc = Document()
        p = doc.add_paragraph()
        p.add_run().font.size = Pt(48)
        p.add_run(' ').bold = True
        p.add_run('正文').font.size = Pt(12)
        doc.add_paragraph().add_run(' ')
        doc.styles['Normal'].delete()
        doc.styles['Default Paragraph Font'].delete()
        row, = scan(doc)
        self.assertEqual((row['size'], row['bold'], row['level']), (12, 0, 0))
        self.assertEqual(len(row['runs']), 3)

    def test_cascade(self):
        doc = Document()
        defaults = doc.styles.element.xpath('./w:docDefaults/w:rPrDefault/w:rPr')[0]
        defaults.find(qn('w:sz')).set(qn('w:val'), '26')
        base = doc.styles.add_style('Base', WD_STYLE_TYPE.PARAGRAPH)
        base.font.bold = True
        base.paragraph_format.space_before = Pt(8)
        base.paragraph_format.space_after = Pt(7)
        base.paragraph_format.line_spacing = 1.5
        derived = doc.styles.add_style('Derived', WD_STYLE_TYPE.PARAGRAPH)
        derived.base_style = base
        derived.font.name = 'Arial'
        derived.paragraph_format.first_line_indent = Pt(24)
        p = doc.add_paragraph('abc', derived)
        p.paragraph_format.space_after = Pt(4)
        emphasis = doc.styles.add_style('Term', WD_STYLE_TYPE.CHARACTER)
        emphasis.font.size = Pt(15)
        emphasis.font.italic = True
        p.add_run('x', emphasis)
        run = p.add_run('yz', emphasis)
        run.font.size = Pt(10)
        run.italic = run.bold = False
        row, = scan(doc)
        self.assertEqual([r['size'] for r in row['runs']], [13, 15, 10])
        self.assertEqual([r['protected'] for r in row['runs']], [False, True, False])
        self.assertAlmostEqual(row['bold'], 4 / 6)
        self.assertEqual(row['font'], 'Arial')
        self.assertEqual((row['before'], row['after'], row['line'], row['indent']), (8, 4, 1.5, 24))
        shallow, = scan(doc, shallow=True)
        self.assertEqual((shallow['before'], shallow['after'], shallow['bold']), (0, 4, 0))

    def test_anchor_stability_and_isolation(self):
        doc = Document()
        doc.sections[0].header.add_paragraph('Header')
        doc.sections[0].footer.add_paragraph('Footer')
        cell = doc.add_table(1, 1).cell(0, 0)
        cell.text = 'Table'
        style = doc.styles.add_style('代码块', WD_STYLE_TYPE.PARAGRAPH)
        doc.add_paragraph('print(1)', style)
        key = qn('w14:paraId')
        for _ in range(2):
            doc.add_paragraph('正文')._p.set(key, '12345678')
        doc.add_paragraph('新段')
        ids = [r['id'] for r in scan(doc)]
        self.assertEqual(ids[0], '12345678')
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(len(ids), 3)
        self.assertIsNone(cell.paragraphs[0]._p.get(key))
        stream = BytesIO()
        doc.save(stream)
        self.assertEqual([r['id'] for r in scan(Document(stream))], ids)

    def test_table_anchor_and_east_asian_font(self):
        doc = Document()
        p = doc.add_paragraph('中文')
        p.runs[0].font.name = 'Arial'
        p.runs[0]._r.rPr.rFonts.set(qn('w:eastAsia'), '黑体')
        cell = doc.add_table(1, 1).cell(0, 0).paragraphs[0]
        key = qn('w14:paraId')
        for paragraph in (cell, p):
            paragraph._p.set(key, '00000001')
        row, = features(scan(doc))
        self.assertEqual(row['font'], '黑体')
        self.assertEqual(cell._p.get(key), '00000001')
        self.assertEqual(row['id'], '00000002')

    def test_columns(self):
        doc = Document()
        doc.sections[0]._sectPr.find(qn('w:cols')).set(qn('w:num'), '2')
        with self.assertRaises(ValueError):
            scan(doc)

    def test_outline_numbering_and_inline(self):
        doc = Document()
        doc.add_heading('标题', 2)
        p = doc.add_paragraph('O(n', 'List Number')
        p.add_run('2').font.superscript = True
        p.add_run(')')
        p._p.append(OxmlElement('m:oMath'))
        title, body = scan(doc)
        self.assertEqual(title['level'], 2)
        self.assertTrue(body['numbered'])
        self.assertTrue(body['runs'][1]['protected'])
        self.assertEqual(body['text'], 'O(n2)')

    def test_document_relative_features(self):
        doc = Document()
        p = doc.add_paragraph('1.2 模块设计')
        p.runs[0].bold = True
        p.runs[0].font.size = Pt(18)
        for _ in range(5):
            doc.add_paragraph('这是正文。').runs[0].font.size = Pt(12)
        rows = scan(doc)
        features(rows)
        self.assertEqual(rows[0]['suggested'], 2)
        self.assertGreater(rows[0]['score'], .75)
        self.assertEqual(rows[0]['vector'][0], 1.5)
        self.assertEqual(rows[1]['suggested'], 0)
        self.assertEqual(features([]), [])
