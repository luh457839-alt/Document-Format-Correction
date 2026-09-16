from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.python.api.python_tool_runner import PythonToolRunnerError, execute_tool_request


class PythonToolRunnerTest(unittest.TestCase):
    def test_inspect_document_returns_summary_without_mutating_doc(self) -> None:
        source = {"id": "doc1", "version": "v1", "nodes": [{"id": "n1", "text": "hello"}]}
        result = execute_tool_request({"action": "execute", "toolName": "inspect_document", "input": {"doc": source, "context": {}}})
        self.assertEqual(result["summary"], "Inspected 1 node(s).")
        self.assertEqual(result["doc"], source)
        self.assertIsNot(result["doc"], source)

    def test_docx_observation_attaches_observation_to_metadata(self) -> None:
        try:
            import docx  # type: ignore
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"python-docx not available: {exc}") from exc
        with tempfile.TemporaryDirectory() as temp_dir:
            docx_path = Path(temp_dir) / "sample.docx"
            document = docx.Document()
            document.add_paragraph("hello")
            document.save(docx_path)
            result = execute_tool_request({
                "action": "execute",
                "toolName": "docx_observation",
                "input": {
                    "doc": {"id": "doc1", "version": "v1", "nodes": []},
                    "operation": {"id": "observe", "type": "set_font", "payload": {"docxPath": str(docx_path)}},
                    "context": {},
                },
            })
            self.assertIn("document_meta", result["doc"]["metadata"]["docxObservation"])

    def test_write_operation_normalizes_supported_in_memory_payloads(self) -> None:
        source = {"id": "doc1", "version": "v1", "nodes": [{"id": "p_0_r_0", "text": "hello"}]}
        result = execute_tool_request({
            "action": "execute",
            "toolName": "write_operation",
            "input": {
                "doc": source,
                "operation": {"id": "font", "type": "set_font", "targetNodeId": "p_0_r_0", "payload": {"font_name": "SimSun"}},
                "context": {"dryRun": False},
            },
        })
        self.assertEqual(result["doc"]["nodes"][0]["style"]["font_name"], "SimSun")
        self.assertEqual(result["summary"], "Applied set_font to p_0_r_0.")

    def test_write_operation_batches_multiple_nodes(self) -> None:
        result = execute_tool_request({
            "action": "execute",
            "toolName": "write_operation",
            "input": {
                "doc": {"nodes": [{"id": "a"}, {"id": "b"}]},
                "operation": {"id": "bold", "type": "set_bold", "targetNodeIds": ["a", "b"], "payload": {"is_bold": True}},
                "context": {},
            },
        })
        self.assertEqual([node["style"]["is_bold"] for node in result["doc"]["nodes"]], [True, True])

    def test_materialize_document_rejects_legacy_writer_without_creating_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "output.docx"
            with self.assertRaises(PythonToolRunnerError) as raised:
                execute_tool_request({
                    "action": "execute",
                    "toolName": "materialize_document",
                    "input": {"doc": {"nodes": [], "metadata": {"outputDocxPath": str(output)}}, "context": {}},
                })
            self.assertEqual(raised.exception.code, "E_DOCX_UNSAFE_OPERATION")
            self.assertFalse(output.exists())

    def test_structural_operations_reject_legacy_writer(self) -> None:
        for operation, payload in (("merge_paragraph", {}), ("split_paragraph", {"split_offset": 1})):
            with self.subTest(operation=operation), self.assertRaises(PythonToolRunnerError) as raised:
                execute_tool_request({
                    "action": "execute",
                    "toolName": "write_operation",
                    "input": {
                        "doc": {"nodes": [{"id": "p_0_r_0", "text": "hello"}]},
                        "operation": {"id": operation, "type": operation, "targetNodeId": "p_0_r_0", "payload": payload},
                        "context": {},
                    },
                })
            self.assertEqual(raised.exception.code, "E_DOCX_UNSAFE_OPERATION")

    def test_invalid_line_spacing_is_structured(self) -> None:
        with self.assertRaises(PythonToolRunnerError) as raised:
            execute_tool_request({
                "action": "execute",
                "toolName": "write_operation",
                "input": {
                    "doc": {"nodes": [{"id": "n1"}]},
                    "operation": {"id": "spacing", "type": "set_line_spacing", "targetNodeId": "n1", "payload": {"line_spacing": {"mode": "exact"}}},
                    "context": {},
                },
            })
        self.assertEqual(raised.exception.code, "E_INVALID_OPERATION_PAYLOAD")

    def test_observation_dependency_failures_are_classified(self) -> None:
        with patch("src.python.api.python_tool_runner._parse_docx_state", side_effect=RuntimeError("lxml is required: import failed")):
            with self.assertRaises(PythonToolRunnerError) as raised:
                execute_tool_request({
                    "action": "execute",
                    "toolName": "docx_observation",
                    "input": {
                        "doc": {"nodes": []},
                        "operation": {"id": "observe", "type": "set_font", "payload": {"docxPath": "missing.docx"}},
                        "context": {},
                    },
                })
        self.assertEqual(raised.exception.code, "E_PYTHON_DEPENDENCY_MISSING")

    def test_unknown_tool_raises_structured_error(self) -> None:
        with self.assertRaises(PythonToolRunnerError) as raised:
            execute_tool_request({"action": "execute", "toolName": "unknown", "input": {"doc": {"nodes": []}, "context": {}}})
        self.assertEqual(raised.exception.code, "E_TOOL_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
