"""Native bridge boundary tests and opt-in real Word checks on disposable documents."""

import os
from io import BytesIO
from pathlib import Path
from subprocess import TimeoutExpired
from zipfile import ZipFile

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.shared import Pt

from . import native
from .package import check_package


def _save(doc):
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


def _fixture(edited=False):
    doc = Document()
    title = doc.add_paragraph('2. 方法' if edited else '方法')
    title.runs[0].font.size = Pt(16 if edited else 10)
    p = doc.add_paragraph('第二段内容保持一致。')
    p.runs[0].bold = edited
    p.runs[0].font.size = Pt(14 if edited else 11)
    return _save(doc)


def test_capabilities_and_absent_word(monkeypatch):
    info = native.capabilities()
    assert isinstance(info['word'], bool) and isinstance(info['pdf'], bool)
    assert isinstance(info['engine'], str)
    monkeypatch.setattr(native, 'capabilities', lambda: dict(word=False, pdf=False, engine=''))
    with pytest.raises(RuntimeError, match='Word'):
        native.pdf(_fixture())
    with pytest.raises(RuntimeError, match='Word'):
        native.compare(_fixture(), _fixture(True))


def test_invalid_and_identical_never_launch(monkeypatch):
    monkeypatch.setattr(native, '_run', lambda *a: pytest.fail('unexpected Word launch'))
    doc = _fixture()
    with pytest.raises(ValueError):
        native.compare(doc, doc)
    with pytest.raises(ValueError):
        native.pdf(b'not a document')


@pytest.mark.parametrize('kind', ['external', 'field', 'object', 'tracked', 'template', 'update', 'protected'])
def test_unsupported_inputs_never_launch(monkeypatch, kind):
    monkeypatch.setattr(native, '_run', lambda *a: pytest.fail('unexpected Word launch'))
    doc = Document()
    p = doc.add_paragraph('正文')
    if kind == 'external':
        doc.part.relate_to('https://example.invalid/item', RT.IMAGE, is_external=True)
    elif kind == 'field':
        for piece in ('INCLU', 'DETEXT "file"'):
            instr = OxmlElement('w:instrText')
            instr.text = piece
            p.add_run()._r.append(instr)
    elif kind == 'object':
        p.add_run()._r.append(OxmlElement('w:object'))
    elif kind == 'tracked':
        ins = OxmlElement('w:ins')
        ins.set(qn('w:id'), '1')
        ins.set(qn('w:author'), '作者')
        p._p.append(ins)
    elif kind == 'template':
        doc.settings.element.append(OxmlElement('w:attachedTemplate'))
    elif kind == 'protected':
        lock = OxmlElement('w:documentProtection')
        lock.set(qn('w:enforcement'), '1')
        doc.settings.element.append(lock)
    else:
        doc.settings.element.append(OxmlElement('w:updateFields'))
    data = _save(doc)
    with pytest.raises(ValueError):
        native.compare(_fixture(), data)
    with pytest.raises(ValueError):
        native.pdf(data)


def test_reject_failed_outputs(monkeypatch):
    monkeypatch.setattr(native, '_run', lambda *args: _fixture(True))
    with pytest.raises(ValueError):
        native.compare(_fixture(), _fixture(True))
    with pytest.raises(ValueError):
        native.pdf(_fixture())


def test_worker_timeout_disposes_private_folder(monkeypatch):
    directories = []

    def hang(command, **kwargs):
        directories.append(Path(kwargs['cwd']))
        raise TimeoutExpired(command, kwargs['timeout'])

    monkeypatch.setattr(native, 'capabilities', lambda: dict(word=True, pdf=True, engine='Word'))
    monkeypatch.setattr(native.subprocess, 'run', hang)
    with pytest.raises(RuntimeError, match='超时'):
        native.pdf(_fixture())
    assert len(directories) == 1 and not directories[0].exists()


@pytest.mark.skipif(os.getenv('COURSE_TEST_WORD') != '1', reason='requires interactive Windows + Word')
def test_real_word_roundtrip(tmp_path):
    before, after = _fixture(), _fixture(True)
    result = native.compare(before, after)
    check_package(result)
    with ZipFile(BytesIO(result)) as package:
        xml = package.read('word/document.xml')
        assert b'rPrChange' in xml and b'<w:ins ' in xml
    assert native.pdf(after).startswith(b'%PDF-')
    path = tmp_path / 'comparison.docx'
    path.write_bytes(result)
    with native._word() as app:
        for accept in (True, False):
            doc = native._open(app, path)
            if accept:
                doc.AcceptAllRevisions()
            else:
                doc.RejectAllRevisions()
            assert doc.Revisions.Count == 0
            assert doc.Paragraphs(1).Range.Text.rstrip() == ('2. 方法' if accept else '方法')
            second = doc.Paragraphs(2).Range.Characters(1)
            assert second.Font.Size == (14 if accept else 11)
            assert bool(second.Font.Bold) == accept
            del second
            doc.Close(SaveChanges=0)
            del doc
        del app
    assert path.read_bytes() == result
