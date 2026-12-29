import pytest

from . import benchmark as pre
from .benchmark import _measure, demo
from .workflow import review


def test_frozen_evidence_scores_every_role_change():
    source = demo()
    audit, output = review(source)
    assert output
    roles = {r['id']: r['role'] for r in audit['rows']}
    original = _measure(source, roles, audit, output, audit['rules'])
    facts = pre.effects(source, output)
    frozen = dict(original, **facts)
    for label in range(-1, 4):
        updated = dict.fromkeys(roles, label)
        direct = _measure(source, updated, audit, output, audit['rules'])
        result = pre.rescore(frozen, updated)
        assert result == dict(direct, **facts)
    assert frozen == dict(original, **facts)
    with pytest.raises(ValueError):
        pre.rescore(frozen, {})


def test_unchanged_prediction_with_failed_readback():
    row = dict(produced=True, labels={'x': 1}, predictions={'x': 1},
               failed_ids=['x'], changed=['x'], promoted=['x'], repaired=[], false_edits=[])
    assert pre.rescore(row, {'x': 1})['repaired'] == []
    assert pre.rescore(row, {'x': 0})['false_edits'] == ['x']
    assert pre.rescore(row, {'x': -1})['false_edits'] == ['x']


def test_human_reconciliation_reuses_exact_predictions(tmp_path, monkeypatch):
    import csv
    import json
    from . import preliminary as run
    from .holdout import generate

    samples = tmp_path / 'samples'
    generate(samples, 1, 812)
    monkeypatch.setattr(run, 'SAMPLES', samples)
    snapshot = tmp_path / 'snapshot'
    snapshot.mkdir()
    source, = (samples / 'data').glob('*.docx')
    data, labels = pre._read_pair(source)
    entry = dict(sha256=pre.sha256(data).hexdigest(), decisions={k: dict(role=v) for k,v in labels.items()})
    (snapshot/'decisions.json').write_text(json.dumps(dict(status='provisional', files={source.name:entry})))
    audit, output = review(data)
    item = _measure(data, labels, audit, output, audit['rules'])
    item.update(reference='assistant-provisional', file=source.name, input_sha256=entry['sha256'])
    evidence = snapshot/'evidence.jsonl'
    evidence.write_text(''.join(json.dumps(dict(item, variant=v)) + '\n' for v in pre.VARIANTS))
    original = evidence.read_bytes()
    destination = tmp_path / 'recalculated'
    with pytest.raises(ValueError, match='待复核'):
        run.reconcile(snapshot, destination)
    assert not destination.exists()
    table = samples/'review.csv'
    with table.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        row.update(reviewer='test-only', role=row['proposed'], decision='通过')
    row = next(r for r in rows if r['proposed'] == '1')
    row.update(decision='争议', role='0', judge='test-only-B', final='0', reason='fixture')
    with table.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    run.reconcile(snapshot, destination)
    diff = json.loads((destination/'differences.json').read_bytes())
    assert len(diff['changes']) == 1 and diff['reviewed'] == len(rows)
    assert diff['human_minus_assistant']['full']['repaired'] == -1
    checked = [json.loads(s) for s in (destination/'evidence.jsonl').read_bytes().splitlines()]
    assert len(checked) == len(pre.VARIANTS)
    # This fixture already had Heading 1. Re-labelling it does not create a new promotion.
    expected = _measure(data, dict(labels, **{row['anchor'][1:]: 0}), audit, output, audit['rules'])
    for result in checked:
        assert result['reference'] == 'human-reviewed'
        for key in ('predictions', 'output_sha256', 'false_edits', 'repaired', 'labels', 'tokens'):
            assert result[key] == expected[key]
        assert len(result['repaired']) == len(item['repaired']) - 1
    assert evidence.read_bytes() == original
    with pytest.raises(FileExistsError):
        run.reconcile(snapshot, destination)
    evidence.write_text(json.dumps(dict(item, variant='full', semantics='v2')))
    with pytest.raises(ValueError, match='v1'):
        run.reconcile(snapshot, tmp_path / 'mixed')
