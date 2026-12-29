from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml import etree

from .package import check_package


def archive(doc, change):
    buf = BytesIO()
    doc.save(buf)
    with ZipFile(buf) as source:
        parts = {name: source.read(name) for name in source.namelist()}
    change(parts)
    out = BytesIO()
    with ZipFile(out, 'w') as target:
        for name, content in parts.items():
            target.writestr(name, content)
    return out.getvalue()


@pytest.mark.parametrize('issue', ['duplicate', 'missing', 'wrong_kind', 'parent',
                                   'unexpected', 'duplicate_type', 'bad_xml', 'wrong_root'])
def test_malformed_packages_rejected_at_ingress(issue):
    def change(parts):
        name = '_rels/.rels'
        root = etree.fromstring(parts[name])
        main = next(child for child in root if child.get('Type').endswith('/officeDocument'))
        if issue == 'duplicate':
            root[0].set('Id', root[1].get('Id'))
        elif issue == 'missing':
            root.remove(main)
        elif issue == 'wrong_kind':
            main.set('Target', 'word/styles.xml')
        elif issue == 'parent':
            parts['word/_rels/document.xml.rels'] = parts['word/_rels/document.xml.rels'].replace(
                b'Target="styles.xml"', b'Target="../../word/styles.xml"')
        elif issue == 'unexpected':
            parts['word/unknown.part'] = b'unknown'
        elif issue == 'duplicate_type':
            types = etree.fromstring(parts['[Content_Types].xml'])
            types.append(etree.fromstring(etree.tostring(types[-1])))
            parts['[Content_Types].xml'] = etree.tostring(types)
        elif issue == 'bad_xml':
            parts['word/styles.xml'] = b'<styles>'
        elif issue == 'wrong_root':
            parts['word/styles.xml'] = parts['word/document.xml']
        parts[name] = etree.tostring(root)

    with pytest.raises(ValueError):
        check_package(archive(Document(), change), validate=False)


def test_dangling_hyperlink():
    doc = Document()
    link = OxmlElement('w:hyperlink')
    link.set(qn('r:id'), 'rIdMissing')
    doc.add_paragraph('内容')._p.append(link)
    with pytest.raises(ValueError, match='rIdMissing'):
        check_package(archive(doc, lambda _: None))


def test_header_xsd():
    doc = Document()
    p = doc.sections[0].header.add_paragraph('页眉')
    p._p.append(OxmlElement('w:pPr'))
    with pytest.raises(ValueError, match='XSD'):
        check_package(archive(doc, lambda _: None))


def test_duplicate_numbering_definition():
    doc = Document()
    nums = doc.part.numbering_part.element.xpath('./w:num')
    nums[1].set(qn('w:numId'), nums[0].get(qn('w:numId')))
    with pytest.raises(ValueError, match='numId'):
        check_package(archive(doc, lambda _: None), validate=False)


def test_corrupt_archive():
    with pytest.raises(ValueError, match='压缩包'):
        check_package(b'not a docx')
