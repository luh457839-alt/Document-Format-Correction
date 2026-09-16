from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path


class OpenXmlValidatorTest(unittest.TestCase):
    def test_project_pins_sdk_and_validates_real_docx_as_json(self) -> None:
        root = Path(__file__).resolve().parents[1]
        project = root / "tools" / "openxml-validator" / "OpenXmlValidator.csproj"
        self.assertTrue(project.is_file())
        project_text = project.read_text(encoding="utf-8")
        self.assertIn("<TargetFramework>net8.0</TargetFramework>", project_text)
        self.assertIn('PackageReference Include="DocumentFormat.OpenXml" Version="3.5.1"', project_text)

        completed = subprocess.run(
            [
                "dotnet",
                "run",
                "--project",
                str(project),
                "--configuration",
                "Release",
                "--",
                str(root / "docs" / "标准正文样本.docx"),
            ],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
            timeout=120,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(set(payload), {"valid", "errors", "warnings"})
        self.assertTrue(payload["valid"])
        self.assertEqual(payload["errors"], [])
        self.assertIsInstance(payload["warnings"], list)


if __name__ == "__main__":
    unittest.main()
