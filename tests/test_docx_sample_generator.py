from __future__ import annotations

import unittest
from pathlib import Path


class DocxSampleCorpusTest(unittest.TestCase):
    def test_expected_real_samples_exist_and_open_read_only(self) -> None:
        try:
            import docx  # type: ignore
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"python-docx not available: {exc}") from exc

        docs_dir = Path(__file__).resolve().parents[1] / "docs"
        expected_names = [
            "标准正文样本.docx",
            "含图片样本.docx",
            "含超链接样本.docx",
            "含页眉页脚样本.docx",
            "样式与编号差异样本.docx",
            "settings敏感样本.docx",
            "脏文档样本.docx",
            "高风险复杂样本.docx",
        ]
        self.assertEqual(sorted(path.name for path in docs_dir.glob("*.docx")), sorted(expected_names))
        for name in expected_names:
            with self.subTest(name=name):
                document = docx.Document(docs_dir / name)
                self.assertGreaterEqual(len(document.paragraphs), 1)


if __name__ == "__main__":
    unittest.main()
