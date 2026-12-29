import unittest
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

from course_review.writer import repair, verify


def save(doc):
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


def paragraph(doc, index, text):
    p = doc.add_paragraph(text)
    p._p.set(qn('w14:paraId'), f'{index:08X}')
    return p


class WriterTest(unittest.TestCase):
    def setUp(self):
        doc = Document()
        doc.sections[0].header.add_paragraph('页眉')
        p = paragraph(doc, 1, '复杂度')
        run = p.runs[0]
        run.bold = False
        run.underline = True
        run.font.size = Pt(10)
        run.font.name = 'Arial'
        run._r.rPr.rFonts.set(qn('w:eastAsiaTheme'), 'minorEastAsia')
        p.add_run('n').italic = True
        p.add_run('2').font.superscript = True
        p._p.append(OxmlElement('m:oMath'))
        paragraph(doc, 2, '正文').style = 'Heading 2'
        paragraph(doc, 3, '跳过').style = 'Title'
        doc.add_table(1, 1).cell(0, 0).text = '表格'
        self.original = save(doc)
        self.roles = {'00000001': 1, '00000002': 0, '00000003': -1}
        self.rules = {'1': dict(size=16, font='黑体', align='center', bold=True,
                                line=1.5, before=8, after=5, indent=0),
                      '0': dict(indent=24, bold=False)}

    def test_format_and_protected_runs(self):
        out = repair(self.original, self.roles, self.rules)
        result = verify(self.original, out, self.roles, self.rules)
        self.assertTrue(result['effective'] and result['fingerprint'], result)
        title, body, skip = Document(BytesIO(out)).paragraphs
        self.assertEqual([title.style.name, body.style.name, skip.style.name],
                         ['Heading 1', 'Normal', 'Title'])
        self.assertEqual(title._p.pPr.outlineLvl.val, 0)
        self.assertTrue(title.runs[0].underline)
        self.assertEqual(title.runs[0].font.size.pt, 16)
        self.assertNotIn('eastAsiaTheme', title.runs[0]._r.xml)
        self.assertTrue(title.runs[1].italic)
        self.assertTrue(title.runs[2].font.superscript)
        self.assertIsNone(title.runs[2].font.size)
        self.assertEqual(body.paragraph_format.first_line_indent.pt, 24)

    def test_style_only_and_retry(self):
        out = repair(self.original, self.roles, self.rules, style_only=True)
        result = verify(self.original, out, self.roles, self.rules)
        self.assertTrue(result['fingerprint'], result)
        self.assertFalse(result['effective'])
        self.assertIn('00000001', result['failed_ids'])
        out = repair(self.original, self.roles, self.rules, retry_ids=result['failed_ids'])
        self.assertTrue(verify(self.original, out, self.roles, self.rules)['effective'])

    def test_conflicting_overrides_expose_style_values(self):
        doc = Document(BytesIO(self.original))
        heading = doc.styles['Heading 1']
        heading.font.size = Pt(16)
        heading.font.bold = True
        fonts = heading.element.rPr.rFonts
        fonts.attrib.pop(qn('w:eastAsiaTheme'), None)
        fonts.set(qn('w:eastAsia'), '黑体')
        doc.paragraphs[0].runs[0]._r.rPr.rFonts.set(qn('w:cs'), 'Arabic')
        original = save(doc)
        out = repair(original, self.roles, self.rules)
        run = Document(BytesIO(out)).paragraphs[0].runs[0]
        self.assertIsNone(run.font.size)
        self.assertIsNone(run.bold)
        self.assertTrue(run.underline)
        self.assertEqual(dict(run._r.rPr.rFonts.attrib), {qn('w:cs'): 'Arabic'})
        result = verify(original, out, self.roles, self.rules)
        self.assertTrue(result['effective'] and result['fingerprint'], result)

    def test_object_counts_and_mutations(self):
        doc = Document(BytesIO(self.original))
        drawing = OxmlElement('w:drawing')
        drawing.append(OxmlElement('c:chart'))
        drawing.append(OxmlElement('a:blip'))
        doc.paragraphs[0].add_run()._r.append(drawing)
        original = save(doc)
        out = repair(original, self.roles, self.rules)
        result = verify(original, out, self.roles, self.rules)
        self.assertEqual(result['expected_counts'], dict(math=1, charts=1, images=1))
        self.assertEqual(result['actual_counts'], result['expected_counts'])
        for key, tag in [('charts', 'c:chart'), ('images', 'a:blip'), ('math', 'm:oMath')]:
            with self.subTest(key=key):
                doc = Document(BytesIO(out))
                obj = next(doc.element.iter(qn(tag)))
                obj.getparent().remove(obj)
                result = verify(original, save(doc), self.roles, self.rules)
                self.assertFalse(result['fingerprint'])
                self.assertEqual(result['actual_counts'][key], 0)

    def test_tampering(self):
        out = repair(self.original, self.roles, self.rules)
        for kind in ('table', 'formula', 'header', 'inline', 'media'):
            with self.subTest(kind=kind):
                doc = Document(BytesIO(out))
                title = doc.paragraphs[0]
                if kind == 'table':
                    doc.tables[0].cell(0, 0).text = '改'
                elif kind == 'formula':
                    title._p.remove(title._p.find(qn('m:oMath')))
                elif kind == 'header':
                    doc.sections[0].header.add_paragraph('改')
                elif kind == 'inline':
                    title.runs[1].italic = False
                stream = BytesIO(save(doc))
                if kind == 'media':
                    with ZipFile(stream, 'a') as package:
                        package.writestr('word/media/a.jpg', b'changed')
                result = verify(self.original, stream.getvalue(), self.roles, self.rules)
                self.assertFalse(result['fingerprint'], result)

    def test_numbering(self):
        doc = Document()
        for index, text in enumerate(['1. 标题', '3. 不匹配', '3、不同标点', '4. 普通'], 1):
            p = paragraph(doc, index, text)
            if index < 4:
                num = p._p.get_or_add_pPr().get_or_add_numPr()
                num.get_or_add_numId().val = 5
                num.get_or_add_ilvl().val = 0
        original = save(doc)
        roles = {f'{i:08X}': 1 for i in range(1, 5)}
        out = repair(original, roles, self.rules)
        result = verify(original, out, roles, self.rules)
        self.assertTrue(result['fingerprint'], result)
        self.assertEqual(result['removed_prefixes'], {'00000001': '1. '})
        self.assertEqual([p.text for p in Document(BytesIO(out)).paragraphs],
                         ['标题', '3. 不匹配', '3、不同标点', '4. 普通'])

    def test_style_inheritance_survives_reassignment(self):
        from .perception import scan

        doc = Document()
        doc.styles['List Number'].font.italic = True
        paragraph(doc, 1, '变量').style = 'List Number'
        original = save(doc)
        roles = {'00000001': 0}
        out = repair(original, roles, self.rules)
        row, = scan(Document(BytesIO(out)))
        self.assertTrue(row['numbered'])
        self.assertTrue(row['runs'][0]['protected'])
        self.assertTrue(verify(original, out, roles, self.rules)['fingerprint'])

    def test_heading_style_does_not_introduce_numbering(self):
        doc = Document()
        paragraph(doc, 1, '第十章 结论')
        props = doc.styles['Heading 1'].element.get_or_add_pPr()
        props.get_or_add_numPr().get_or_add_numId().val = 5
        original = save(doc)
        roles = {'00000001': 1}
        out = repair(original, roles, self.rules)
        p = Document(BytesIO(out)).paragraphs[0]
        self.assertEqual(p._p.pPr.numPr.numId.val, 0)
        self.assertEqual(p.text, '第十章 结论')
        self.assertEqual(out, repair(out, roles, self.rules))
        self.assertTrue(verify(original, out, roles, self.rules)['fingerprint'])

    def test_multilevel_and_ambiguous_prefixes(self):
        from copy import deepcopy

        doc = Document()
        root = doc.part.numbering_part.element
        abstract = root.xpath('./w:abstractNum[@w:abstractNumId="7"]')[0]
        abstract.find(qn('w:multiLevelType')).set(qn('w:val'), 'multilevel')
        second = deepcopy(abstract.find(qn('w:lvl')))
        second.set(qn('w:ilvl'), '1')
        second.remove(second.find(qn('w:pStyle')))
        second.find(qn('w:lvlText')).set(qn('w:val'), '%1.%2')
        abstract.append(second)
        roles = {}
        for index, (level, text) in enumerate([(0,'1. 需求'), (1,'1.1 范围'), (1,'1.4 保留'),
                                               (0,'2. 2. 有歧义'), (1,'2.1 重启')], 1):
            roles[f'{index:08X}'] = level + 1
            num = paragraph(doc, index, text)._p.get_or_add_pPr().get_or_add_numPr()
            num.get_or_add_numId().val = 5
            num.get_or_add_ilvl().val = level
        original = save(doc)
        out = repair(original, roles, self.rules)
        self.assertEqual([p.text for p in Document(BytesIO(out)).paragraphs],
                         ['需求', '范围', '1.4 保留', '2. 2. 有歧义', '重启'])
        self.assertEqual(out, repair(out, roles, self.rules))
        self.assertTrue(verify(original, out, roles, self.rules)['fingerprint'])

    def test_missing_anchor_cannot_be_regenerated_during_verification(self):
        out = repair(self.original, self.roles, self.rules)
        doc = Document(BytesIO(out))
        del doc.paragraphs[0]._p.attrib[qn('w14:paraId')]
        result = verify(self.original, save(doc), self.roles, self.rules)
        self.assertFalse(result['effective'])

    def test_add_missing_heading(self):
        doc = Document()
        doc.styles['Heading 1'].delete()
        paragraph(doc, 1, '标题')
        original = save(doc)
        roles = {'00000001': 1}
        out = repair(original, roles, self.rules)
        result = verify(original, out, roles, self.rules)
        self.assertTrue(result['effective'] and result['fingerprint'], result)
