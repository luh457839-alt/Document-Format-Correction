import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document

from course_review.benchmark import (
    _measure, _read_pair, _summary, _write_pair, demo, evaluate, inject, samples, train,
)
from course_review.perception import features, scan
from course_review.writer import repair


class BenchmarkTests(unittest.TestCase):
    def test_labels_and_injection(self):
        data, labels = next(samples(123, 1))
        doc = Document(BytesIO(data))
        rows = features(scan(doc))
        self.assertEqual(set(labels), {row['id'] for row in rows})
        self.assertEqual(set(labels.values()), {-1, 0, 1, 2, 3})
        self.assertFalse(any(row['level'] for row in rows))
        self.assertTrue(doc.element.xpath('//m:oMath'))
        self.assertTrue(doc.tables)
        self.assertEqual(len(train().predict_proba([row['vector'] for row in rows])), len(rows))
        self.assertTrue(Document(BytesIO(demo())).paragraphs)
        with self.assertRaises(ValueError):
            inject(data)

    def test_external_measurement(self):
        data, labels = next(samples(2026, 1))
        rules = {str(level): dict(font='黑体', size=16) for level in range(1, 4)}
        audit = dict(rows=[dict(id=k, role=v) for k, v in labels.items()],
                     tokens=None, ok=True, elapsed_ms=1.2)
        output = repair(data, labels, rules)
        full = _measure(data, labels, audit, output, rules)
        summary = _summary([full])
        self.assertEqual([summary[k] for k in ('f1', 'fa', 'hfr', 'preservation')], [1, 1, 0, 1])
        style = _measure(data, labels, audit, repair(data, labels, rules, style_only=True), rules)
        self.assertEqual(_summary([style])['fa'], 0)
        failed = _summary([_measure(data, labels, audit, None, rules)])
        self.assertIsNone(failed['hfr'])
        self.assertEqual(failed['preservation'], 0)

    def test_offline_cli_outputs(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'sample.docx'
            _write_pair(path, *next(samples(123, 1)))
            results = path.parent / 'results'
            summary = evaluate(path.parent, results)
            self.assertIn('unavailable', summary['llm'])
            self.assertEqual(summary['full']['outputs'], 1)
            self.assertEqual(len((results / 'evidence.jsonl').read_text(encoding='utf-8').splitlines()), 4)
            self.assertTrue((results / 'metrics.png').is_file())
            path.with_suffix('.json').write_text('{}')
            with self.assertRaises(FileExistsError):
                evaluate(path.parent, results)
            with self.assertRaises(ValueError):
                _read_pair(path)
