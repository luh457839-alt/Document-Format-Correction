from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from uuid import uuid4

from docx import Document

from src.python.api.langgraph_format_bridge import LangGraphFormatBridgeOptions, run_langgraph_format
from src.python.api.template_bridge import TemplateBridgeOptions, run_template_job
from src.python.api.ts_agent_bridge import (
    TsAgentBridgeOptions,
    attach_document,
    create_session,
    submit_agent_turn,
)
from src.python.core.project_paths import PROJECT_ROOT, SESSION_CLI_PATH, TEMPLATE_CLI_PATH


class RuntimeBridgesEndToEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not SESSION_CLI_PATH.exists() or not TEMPLATE_CLI_PATH.exists():
            raise AssertionError("LangGraph CLI build artifacts are missing; run npm run build in src/ts")
        validator_project = PROJECT_ROOT / "tools" / "openxml-validator" / "OpenXmlValidator.csproj"
        completed = subprocess.run(
            ["dotnet", "build", str(validator_project), "--configuration", "Release"],
            cwd=PROJECT_ROOT,
            text=True,
            capture_output=True,
            check=False,
            timeout=120,
        )
        if completed.returncode != 0:
            raise AssertionError(f"Open XML validator build failed: {completed.stderr}")

    def test_session_bridge_runs_success_noop_and_unsafe_through_node(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dfc-session-e2e-") as temp_dir:
            root = Path(temp_dir)
            source = root / "input.docx"
            shutil.copy2(PROJECT_ROOT / "docs" / "标准正文样本.docx", source)

            result = self._run_session_case(root, source, "Session bridge E2E", "session-success")
            response = result["response"]
            self.assertTrue(Path(response["outputDocxPath"]).is_file())
            self.assertTrue(response["validation"]["valid"])
            self.assertEqual(response["artifact"]["path"], response["outputDocxPath"])
            self._assert_openxml_valid(Path(response["outputDocxPath"]))

            noop = self._run_session_case(root, source, "标准正文样本", "session-noop")
            self.assertNotIn("outputDocxPath", noop["response"])
            self.assertTrue(any(item.get("error_code") == "E_PATCH_NO_EFFECT" for item in noop["response"]["diagnostics"]))

            unsafe = self._run_session_case(
                root,
                source,
                "ignored",
                "session-unsafe",
                operation="set_settings_flag",
                payload={"settings": {"zoom": "fullPage"}},
                target_id="target:settings:settings",
                part_path="word/_rels/document.xml.rels",
            )
            self.assertNotIn("outputDocxPath", unsafe["response"])
            self.assertTrue(any(item.get("error_code") == "E_DOCX_UNSAFE_OPERATION" for item in unsafe["response"]["diagnostics"]))
            self.assertEqual(unsafe["turnRun"]["status"], "failed")

    def test_template_bridge_runs_success_noop_and_validation_failure_through_node(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dfc-template-e2e-") as temp_dir:
            root = Path(temp_dir)
            source = root / "input.docx"
            shutil.copy2(PROJECT_ROOT / "docs" / "标准正文样本.docx", source)

            success_config = self._write_template(root / "success.json", "Template bridge E2E")
            success = run_template_job(str(source), str(success_config), options=TemplateBridgeOptions(project_root=PROJECT_ROOT))
            self.assertEqual(success["status"], "executed")
            self.assertTrue(success["validation"]["valid"])
            self.assertTrue(Path(success["artifact"]["path"]).is_file())
            self.assertEqual(success["execution_result"]["output_docx_path"], success["artifact"]["path"])
            self._assert_openxml_valid(Path(success["artifact"]["path"]))

            noop_config = self._write_template(root / "noop.json", "标准正文样本")
            noop = run_template_job(str(source), str(noop_config), options=TemplateBridgeOptions(project_root=PROJECT_ROOT))
            self.assertEqual(noop["status"], "failed")
            self.assertFalse(noop["execution_result"]["applied"])
            self.assertTrue(any(item.get("error_code") == "E_PATCH_NO_EFFECT" for item in noop["diagnostics"]))

            invalid_source = root / "invalid.docx"
            self._copy_with_missing_root_target(source, invalid_source)
            invalid_config = self._write_template(root / "invalid.json", "validation failure")
            invalid = run_template_job(str(invalid_source), str(invalid_config), options=TemplateBridgeOptions(project_root=PROJECT_ROOT))
            self.assertEqual(invalid["status"], "failed")
            self.assertFalse(invalid["execution_result"]["applied"])
            self.assertTrue(any(item.get("error_code") == "E_DOCX_VALIDATION_FAILED" for item in invalid["diagnostics"]))

            legacy = run_template_job(
                str(source),
                str(PROJECT_ROOT / "templates" / "test_1.json"),
                options=TemplateBridgeOptions(project_root=PROJECT_ROOT),
            )
            self.assertEqual(legacy["status"], "executed")
            self.assertTrue(legacy["validation"]["valid"])
            self._assert_openxml_valid(Path(legacy["artifact"]["path"]))

    def test_format_bridge_materializes_openxml_valid_formatting(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dfc-format-e2e-") as temp_dir:
            root = Path(temp_dir)
            source = root / "minimal.docx"
            document = Document()
            document.add_paragraph("format target")
            document.save(source)
            output = root / "formatted.docx"
            operations = [
                ("set_bold", "target:inline:p_0_r_0", {"is_bold": True}),
                ("set_font", "target:inline:p_0_r_0", {"font_name": "Arial"}),
                ("set_alignment", "target:block:p_0", {"paragraph_alignment": "center"}),
                ("set_paragraph_indent", "target:block:p_0", {"first_line_indent_pt": 12}),
            ]
            tool_calls = []
            for index, (operation, target_id, payload) in enumerate(operations):
                tool_calls.append(
                    {
                        "id": f"format-tool-{index}",
                        "name": "write_document",
                        "args": {
                            "request_id": f"format-request-{index}",
                            "operation": operation,
                            "target": {
                                "kind": "patch_targets",
                                "patch_target_ids": [target_id],
                                "patch_part_paths": ["word/document.xml"],
                            },
                            "payload": payload,
                        },
                    }
                )
            result = run_langgraph_format(
                str(source),
                "apply formatting",
                output_path=str(output),
                options=LangGraphFormatBridgeOptions(
                    project_root=PROJECT_ROOT,
                    test_model_steps=[
                        {"type": "ai", "text": "execute", "toolCalls": tool_calls},
                        {"type": "ai", "text": "completed"},
                    ],
                    extra_env={"DFC_TEST_STATIC_MODEL": "1"},
                ),
            )
            response = result["response"]
            artifact_path = Path(response["outputDocxPath"])
            self.assertTrue(artifact_path.is_file())
            self.assertEqual(artifact_path.parent.name, ".dfc-artifacts")
            self._assert_openxml_valid(artifact_path)

    def _run_session_case(
        self,
        root: Path,
        source: Path,
        value: str,
        prefix: str,
        *,
        operation: str = "set_text",
        payload: dict[str, object] | None = None,
        target_id: str = "target:inline:p_0_r_0",
        part_path: str = "word/document.xml",
    ) -> dict[str, object]:
        session_id = f"{prefix}-{uuid4().hex}"
        steps = [
            {
                "type": "ai",
                "text": "execute",
                "toolCalls": [
                    {
                        "id": f"{session_id}-tool",
                        "name": "write_document",
                        "args": {
                            "request_id": f"{session_id}-request",
                            "operation": operation,
                            "target": {
                                "kind": "patch_targets",
                                "patch_target_ids": [target_id],
                                "patch_part_paths": [part_path],
                            },
                            "payload": payload if payload is not None else {"value": value},
                        },
                    }
                ],
            },
            {"type": "ai", "text": "completed"},
        ]
        options = TsAgentBridgeOptions(
            project_root=PROJECT_ROOT,
            state_db_path=root / f"{session_id}.json",
            test_model_steps=steps,
            extra_env={"DFC_TEST_STATIC_MODEL": "1"},
        )
        create_session(session_id, options=options)
        attach_document(session_id, str(source), options=options)
        return submit_agent_turn(session_id, "apply", options=options)

    @staticmethod
    def _write_template(path: Path, value: str) -> Path:
        path.write_text(
            json.dumps(
                {
                    "template_meta": {"id": path.stem, "name": path.stem, "version": "1.0", "schema_version": "2.0"},
                    "graph_task": {
                        "instructions": "apply",
                        "tool_input": {
                            "request_id": f"{path.stem}-write",
                            "operation": "set_text",
                            "target": {
                                "kind": "patch_targets",
                                "patch_target_ids": ["target:inline:p_0_r_0"],
                                "patch_part_paths": ["word/document.xml"],
                            },
                            "payload": {"value": value},
                        },
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return path

    @staticmethod
    def _copy_with_missing_root_target(source: Path, target: Path) -> None:
        with zipfile.ZipFile(source) as input_zip, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as output_zip:
            for info in input_zip.infolist():
                content = input_zip.read(info.filename)
                if info.filename == "_rels/.rels":
                    content = content.replace(b"word/document.xml", b"word/missing.xml")
                output_zip.writestr(info, content)

    @staticmethod
    def _assert_openxml_valid(docx_path: Path) -> None:
        validator = PROJECT_ROOT / "tools" / "openxml-validator" / "bin" / "Release" / "net8.0" / "OpenXmlValidator.dll"
        if not validator.exists():
            raise AssertionError("Open XML validator Release build is missing")
        completed = subprocess.run(
            ["dotnet", str(validator), str(docx_path)],
            cwd=PROJECT_ROOT,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        payload = json.loads(completed.stdout)
        if completed.returncode != 0 or not payload.get("valid"):
            raise AssertionError(f"Open XML validation failed: {payload}")
        if payload.get("errors"):
            raise AssertionError(f"Open XML validator returned errors: {payload['errors']}")


if __name__ == "__main__":
    unittest.main()
