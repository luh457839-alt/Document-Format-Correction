"""Recreate the two anonymized public report body samples from pinned local copies."""
from hashlib import sha256
from pathlib import Path
from argparse import ArgumentParser
from io import BytesIO
import re
from lxml import etree

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT

from .benchmark import _save, _write_pair
from .perception import scan

SOURCES = {
    'database': ('23afd5e2a19e38fc4c4fb81a06e695f5628e08c7da5c7d782cb30523a5d17e92', 79, 374),
    'trees': ('b20a720e774c2f2b6f9dae01dd470c009b41af38a4275a05352e97ccb0a1fdf7', 11, 164),
}


def label(name, i, row):
    # Pinned, zero-based source offsets. Re-evaluate labels if the source changes.
    if name == 'database':
        if re.match(r'^（[0-9]+）|^[图表]\d+-\d+\s', row['text'].strip()):
            return -1
        return row['level']  # Cross-checked against the chapter and section list.
    if i in {13, 91, 136, 157, 163}:
        return 1
    if i in {14, 27, 75, 92, 99, 104, 119, 137, 142, 146}:
        return 2
    if i in {29, 36, 41, 59, 120, 124, 129}:
        return 3
    if any(a <= i <= b for a, b in [(17,21), (23,25), (31,35), (38,40), (43,45),
                                     (47,56), (61,65), (69,69), (71,73), (77,88),
                                     (107,117), (149,155)]):
        return -1
    return 0


def prepare(name, path, destination):
    digest, start, end = SOURCES[name]
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError('源文件与标注版本不一致')
    source = Document(BytesIO(data))
    rows = scan(source)[start:end]
    clean = Document()
    for relation in (RT.STYLES, RT.NUMBERING):
        src = source.part.part_related_by(relation).element
        dst = clean.part.part_related_by(relation).element
        dst[:] = list(src)
        for node in dst.iter():
            for key in list(node.attrib):
                if (etree.QName(key).namespace or '').startswith('http://schemas.microsoft.com/office/word/'):
                    del node.attrib[key]
    labels = {}
    for i, row in enumerate(rows, start):
        paragraph = row['paragraph']._p
        for node in paragraph.xpath('.//w:drawing | .//w:sectPr'):
            node.getparent().remove(node)
        clean.element.body.insert_element_before(paragraph, 'w:sectPr')
        labels[row['id']] = label(name, i, row)
    _write_pair(destination / (name + '.docx'), _save(clean), labels)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('trees', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    for name in SOURCES:
        prepare(name, getattr(args, name), args.destination)
