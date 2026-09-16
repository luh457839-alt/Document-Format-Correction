from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.python.webapp.api_client import ApiClient, ApiClientError, validate_runtime_response


class WebAppApiClientTest(unittest.TestCase):
    def test_runtime_payload_validation_is_canonical_and_legacy_compatible(self) -> None:
        legacy = {"summary": "legacy"}
        self.assertIs(validate_runtime_response(legacy), legacy)
        valid = {"runtimeOutcome": {"status": "completed", "diagnostics": [], "artifact": {"kind": "docx", "path": "out.docx"}}}
        self.assertIs(validate_runtime_response(valid), valid)
        with self.assertRaises(ApiClientError) as context:
            validate_runtime_response({"runtimeOutcome": {"status": "done", "diagnostics": []}})
        self.assertEqual(context.exception.code, "invalid_runtime_payload")

    def test_format_request_uploads_document_and_uses_document_id_and_config(self) -> None:
        client = ApiClient("http://test", poll_interval=0)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.docx"
            source.write_bytes(b"docx")
            calls: list[tuple[str, str, dict]] = []

            def fake_request(method: str, path: str, payload=None):
                calls.append((method, path, dict(payload or {})))
                if path == "/api/workspace/documents":
                    return {"document": {"documentId": "doc-1"}}
                if path == "/api/workspace/default-config":
                    return {"config": {"globalTypography": {}}}
                if path == "/api/workspace/format-runs":
                    return {"job": {"jobId": "format-1", "status": "completed", "outputPath": "out.docx"}}
                return {"job": {"jobId": "format-1", "status": "completed", "outputPath": "out.docx"}}

            with patch.object(client, "_request_json", side_effect=fake_request), patch.object(
                client, "upload_workspace_document", return_value={"document": {"documentId": "doc-1"}}
            ):
                result = client.run_format(str(source), "fix spacing")
            self.assertEqual(result["job"]["jobId"], "format-1")
            format_call = next(call for call in calls if call[1] == "/api/workspace/format-runs")
            self.assertEqual(format_call[2]["documentId"], "doc-1")
            self.assertEqual(format_call[2]["commandText"], "fix spacing")
            self.assertIn("config", format_call[2])

    def test_failed_and_completed_without_artifact_are_not_success(self) -> None:
        client = ApiClient("http://test", poll_interval=0)
        with patch.object(client, "_request_json", return_value={"job": {"status": "failed", "summary": "no-op", "error": {"code": "E_PATCH_NO_EFFECT"}}}):
            with self.assertRaisesRegex(ApiClientError, "no-op"):
                client.poll_formatting_run("job-1", timeout=1)
        with patch.object(client, "_request_json", return_value={"job": {"status": "completed"}}):
            with self.assertRaisesRegex(ApiClientError, "artifact"):
                client.poll_formatting_run("job-1", timeout=1)


if __name__ == "__main__":
    unittest.main()
