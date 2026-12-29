import copy
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import sqlite3

import pytest

from . import versions


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv('COURSE_CHECKPOINT_DB', str(tmp_path / 'state.sqlite3'))


def _audit(output=b'v1', resume='checkpoint1'):
    return dict(ok=True, status='completed', gates=dict(schema=True, fingerprint=True, effective=True),
                input_sha256=sha256(b'source').hexdigest(), output_sha256=sha256(output).hexdigest(),
                template_sha256=sha256(b'tpl').hexdigest(), mode='hybrid', resume_id=resume,
                calls=2, tokens=12, overrides={'p1': 1}, numbers={'p2': '1.1'},
                decisions={'op1': 'approve'}, edits={'p1': {'size': 12}}, approval_count=1,
                rows=[dict(level=0, applied_role=1)], operations=[dict(id='op1', status='applied',
                before=10, actual=12, decision='approve', verified=True)])


def _save(parent=None, output=b'v1', resume='checkpoint1'):
    return versions.save(b'source', b'tpl', '正文宋体', False, '测试.docx', _audit(output, resume), output, parent)


def test_roundtrip_restore_and_fork():
    first = _save()
    rows = versions.history(first['document_id'])
    assert [r['version'] for r in rows] == [1, 0]
    original = first['original_version_id']
    assert first['parent_id'] == original
    v0 = versions.load(original)
    assert v0['output'] == v0['original'] == b'source'
    assert v0['audit']['decisions'] == {'op1': 'reject'}
    assert v0['audit']['rows'][0]['applied_role'] == 0
    assert v0['audit']['edits'] == {} and v0['audit']['approval_count'] == 0
    assert v0['audit']['operations'][0] == dict(id='op1', status='rejected', before=10,
                                              actual=10, decision='reject', verified=False)
    assert versions.load(first['version_id']) == dict(original=b'source', template=b'tpl',
        instruction='正文宋体', use_model=False, filename='测试.docx', audit=first, output=b'v1')
    second = _save(first['version_id'], b'v2', 'checkpoint2')
    undo = versions.restore(original, second['version_id'])
    assert undo['restored_from'] == original and undo['parent_id'] == second['version_id']
    assert undo['resume_id'] == 'checkpoint2' and undo['calls'] == undo['tokens'] == 0
    assert versions.load(undo['version_id'])['output'] == b'source'
    redo = versions.restore(first['version_id'], undo['version_id'])
    assert redo['version'] == 4 and redo['decisions']['op1'] == 'approve'
    assert redo['resume_id'] == 'checkpoint1'
    assert versions.load(redo['version_id'])['output'] == b'v1'
    assert versions.load(first['version_id'])['audit'] == first
    assert versions.restore(first['version_id'], undo['version_id']) == redo
    other = _save()
    with pytest.raises(ValueError):
        versions.restore(first['version_id'], other['version_id'])
    with pytest.raises(KeyError):
        versions.load('missing')


def test_invalid_review_never_saved():
    for patch in [dict(ok=False), dict(gates={}), dict(input_sha256='other'),
                  dict(output_sha256='bad'), dict(template_sha256='bad'),
                  dict(gates=dict(schema=True, effective=True, fingerprint=False))]:
        with pytest.raises(ValueError):
            versions.save(b'source', b'tpl', '', False, 'a.docx', dict(_audit(), **patch), b'v1')
    assert not versions.history()
    first = _save()
    for instruction, online in [('新规范', False), ('正文宋体', True)]:
        with pytest.raises(ValueError):
            versions.save(b'source', b'tpl', instruction, online, 'a.docx', _audit(), b'v1', first['version_id'])
    assert len(versions.history()) == 2


def test_retries_and_branches():
    parent = _save()['version_id']
    batches = [f'out-{i % 5}'.encode() for i in range(15)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        saved = list(pool.map(lambda output: _save(parent, output), batches))
    assert len({a['version_id'] for a in saved}) == 5
    assert [r['version'] for r in versions.history()] == list(range(6, -1, -1))
    for record, content in zip(saved, batches):
        assert versions.load(record['version_id'])['output'] == content
        assert record['parent_id'] == parent


@pytest.mark.parametrize('table,column,value', [('versions', 'output', b'changed'),
    ('documents', 'original', b'bad'), ('documents', 'template', b'bad'),
    ('versions', 'audit', '{}'), ('documents', 'instruction', 'bad')])
def test_corrupt_snapshot_rejected(table, column, value):
    first = _save()
    with sqlite3.connect(versions._path()) as db:
        db.execute(f'UPDATE {table} SET {column}=?', (value,))
    with pytest.raises(ValueError):
        versions.load(first['version_id'])
    with pytest.raises(ValueError):
        versions.restore(first['version_id'], first['original_version_id'])


def test_failure_history_and_redaction():
    first = _save()
    fault = dict(ok=False, status='failed', errors=['failed sk-123456789abcdefghijkl'],
                 credentials=dict(api_key='private'), debug={'authorization': 'private'}, attempts=3)
    frozen = copy.deepcopy(fault)
    versions.record_failure(first['version_id'], fault)
    assert fault == frozen
    failure, = versions.failures(first['document_id'])
    assert failure['attempts'] == 3 and failure['parent_id'] == first['version_id']
    assert 'private' not in str(failure) and 'sk-' not in str(failure)
    assert len(versions.history()) == 2
    assert b'private' not in versions._path().read_bytes()


def test_idempotent_first_request():
    def submit(timing):
        audit = _audit()
        audit['elapsed_ms'] = timing
        return versions.save(b'source', b'tpl', '正文宋体', False, 'a.docx', audit, b'v1',
                             review_request_id='snapshot-A')

    with ThreadPoolExecutor(max_workers=4) as pool:
        records = list(pool.map(submit, [1, 2, 3, 4]))
    assert records == [records[0]] * 4
    assert len(versions.history()) == 2
    with pytest.raises(ValueError):
        versions.save(b'source', b'tpl', '正文仿宋', False, 'a.docx', _audit(), b'v1',
                      review_request_id='snapshot-A')


def test_rollback_interrupted_transaction(monkeypatch):
    insert = versions._insert

    def fail_child(db, document_id, original_id, parent_id, *args):
        if parent_id:
            raise ValueError('模拟中断')
        return insert(db, document_id, original_id, parent_id, *args)

    monkeypatch.setattr(versions, '_insert', fail_child)
    with pytest.raises(ValueError, match='中断'):
        _save()
    assert versions.history() == []
    with sqlite3.connect(versions._path()) as db:
        assert db.execute('SELECT COUNT(*) FROM documents').fetchone()[0] == 0


def test_inspect_roundtrip_and_failure_tampering():
    audit = dict(_audit(b'source'), mode='inspect', status='inspected')
    saved = versions.save(b'source', b'tpl', '', False, 'inspect.docx', audit, b'source')
    assert versions.load(saved['version_id'])['audit']['status'] == 'inspected'
    with pytest.raises(ValueError):
        versions.save(b'source', b'tpl', '', False, 'inspect.docx', dict(_audit(), mode='inspect'), b'v1')
    versions.record_failure(saved['version_id'], {'ok': False, 'errors': ['错误']})
    with sqlite3.connect(versions._path()) as db:
        db.execute("UPDATE failures SET audit='{}'")
    with pytest.raises(ValueError):
        versions.failures(saved['document_id'])


def test_docx_restart_and_exact_restore(tmp_path):
    from io import BytesIO
    import subprocess
    import sys
    from docx import Document

    doc = Document()
    p = doc.add_paragraph('带重音与汉字的样本 Café')
    source, changed = BytesIO(), BytesIO()
    doc.save(source)
    p.style = 'Heading 1'
    doc.save(changed)
    raw, output = source.getvalue(), changed.getvalue()
    audit = dict(_audit(), input_sha256=sha256(raw).hexdigest(), template_sha256=None,
                 output_sha256=sha256(output).hexdigest())
    first = versions.save(raw, None, '一级标题', False, 'sample.docx', audit, output)
    destination = tmp_path / 'download.docx'
    script = """
import sys
from pathlib import Path
from course_review.versions import restore, load
snapshot = restore(sys.argv[1], sys.argv[2])
Path(sys.argv[3]).write_bytes(load(snapshot['version_id'])['output'])
"""
    subprocess.run([sys.executable, '-c', script, first['original_version_id'], first['version_id'],
                    str(destination)], check=True)
    assert destination.read_bytes() == raw
    assert versions.load(first['version_id'])['output'] == output
    assert versions.history()[0]['sha256'] == sha256(raw).hexdigest()


def test_real_review_checkpoint_after_restore():
    from io import BytesIO
    from docx import Document
    from docx.shared import Pt
    from .workflow import review

    doc = Document()
    doc.add_paragraph('这是普通的正文段落。').runs[0].font.size = Pt(9)
    raw = BytesIO()
    doc.save(raw)
    data = raw.getvalue()
    audit, result = review(data, '正文小四', mode='hybrid', interactive=True)
    assert audit['ok'] and data != result
    first = versions.save(data, None, '正文小四', False, 'test.docx', audit, result)
    reset = versions.restore(first['original_version_id'], first['version_id'])
    assert reset['operation_counts'] == {'rejected': len(audit['operations'])}
    restored = versions.load(reset['version_id'])
    assert restored['output'] == data
    audit, replay = review(data, '正文小四', mode='hybrid', resume_id=reset['resume_id'],
                           decisions={key: 'approve' for key in reset['decisions']})
    assert audit['ok'] and audit['reused'] and replay == result
