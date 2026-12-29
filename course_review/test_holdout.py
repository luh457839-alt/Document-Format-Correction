import csv
import json
from io import BytesIO
from pathlib import Path

import pytest
from docx import Document

from .holdout import check, evaluation_pairs, generate, verify
from .package import check_package
from .perception import scan


def test_independent_v2_without_review_table(tmp_path):
    folder = tmp_path / 'samples'
    generate(folder, 3, 99)
    (folder / 'review.csv').unlink()
    original = list(evaluation_pairs(folder, 'v1'))
    current = list(evaluation_pairs(folder, 'v2'))
    assert len(current) == 3
    for (name, data, old), (filename, output, labels) in zip(original, current):
        assert name == filename and data == output
        assert old == json.loads((folder / 'data' / name).with_suffix('.json').read_bytes())
        changes = [k for k in labels if labels[k] != old[k]]
        assert len(changes) == 5
        assert all(old[key] == -1 and labels[key] == 0 for key in changes)
        for row in scan(Document(BytesIO(data))):
            if row['code'] or row['toc'] or row['text'].startswith('图1'):
                assert labels[row['id']] == -1


def test_word_owner_file_during_review(tmp_path, monkeypatch):
    from . import benchmark, roundtrip

    folder = tmp_path / 'holdout'
    generate(folder, 1, 42)
    data = folder / 'data'
    owner = data / '~$1_normal.docx'
    owner.write_bytes(b'Word owner information')
    assert check(folder)['documents'] == 1
    monkeypatch.setattr(roundtrip, 'ROOT', tmp_path)
    output = tmp_path / 'roundtrip'
    roundtrip.run(output)
    assert [p.name for p in output.glob('*.docx')] == ['001_normal.docx']
    summary = benchmark.evaluate(data, tmp_path / 'results')
    assert summary['full']['documents'] == 1
    assert owner.read_bytes() == b'Word owner information'
    for name in ('extra.docx', '~$1_normal.json'):
        extra = data / name
        extra.write_bytes(b'unexpected')
        with pytest.raises(ValueError, match='清单'):
            check(folder)
        extra.unlink()


def test_repeatable_and_aligned(tmp_path):
    first, second = tmp_path / 'first', tmp_path / 'second'
    for directory in (first, second):
        generate(directory, 2, 417)
        check(directory)
    assert (first / 'manifest.json').read_bytes() == (second / 'manifest.json').read_bytes()
    for path in (first / 'data').glob('*.docx'):
        check_package(path.read_bytes())
        doc = Document(path)
        assert doc.inline_shapes and doc.tables and doc.element.xpath('//m:oMath')
        labels = json.loads(path.with_suffix('.json').read_bytes())
        assert set(labels.values()) == {-1, 0, 1, 2, 3}
        assert [row['id'] for row in scan(doc)] == list(labels)


def test_review_and_adjudication(tmp_path):
    folder = tmp_path / 'holdout'
    output = tmp_path / 'approved'
    generate(folder, 1, 123)
    with pytest.raises(ValueError, match='待复核'):
        verify(folder, output)
    assert not output.exists()
    path = folder / 'review.csv'
    with path.open(encoding='utf-8-sig', newline='') as stream:
        table = list(csv.DictReader(stream))

    def save():
        with path.open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=table[0].keys())
            writer.writeheader()
            writer.writerows(table)

    # Simulate decisions exclusively in the test's temporary directory.
    for row in table:
        row.update(reviewer='test-A', role=row['proposed'], decision='通过')
    table[0].update(decision='争议', role='0')
    save()
    with pytest.raises(ValueError, match='裁决'):
        verify(folder, output)
    table[0].update(judge='test-B', final='0', reason='test fixture')
    save()
    verify(folder, output)
    labels = json.loads((output / table[0]['file']).with_suffix('.json').read_bytes())
    assert labels[table[0]['anchor'][1:]] == 0
    table[0]['text'] = 'changed'
    save()
    with pytest.raises(ValueError):
        check(folder)



@pytest.mark.parametrize('target', ['*.docx', '*.json'])
def test_reject_tampered_pair(tmp_path, target):
    folder = tmp_path / 'holdout'
    generate(folder, 1, 8)
    next((folder / 'data').glob(target)).write_bytes(b'changed')
    with pytest.raises(ValueError, match='哈希'):
        check(folder)


def test_reject_missing_or_duplicate_review_and_manifest_edit(tmp_path):
    folder = tmp_path / 'holdout'
    generate(folder, 1, 42)
    table = folder / 'review.csv'
    rows = table.read_bytes().splitlines(keepends=True)
    for edited in (rows[:-1], rows + [rows[-1]]):
        table.write_bytes(b''.join(edited))
        with pytest.raises(ValueError):
            check(folder)
    table.write_bytes(b''.join(rows))
    (folder / 'manifest.json').write_bytes(b'{}')
    with pytest.raises(ValueError, match='清单哈希'):
        check(folder)
