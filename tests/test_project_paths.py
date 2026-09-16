from __future__ import annotations

import unittest
from pathlib import Path

from src.python.api.template_bridge import TemplateBridgeOptions
from src.python.api.ts_agent_bridge import TsAgentBridgeOptions
from src.python.core.model_config import DEFAULT_CONFIG_PATH
from src.python.core.project_paths import (
    FRONTEND_INDEX_HTML,
    LANGGRAPH_TS_ROOT,
    PYTHON_ROOT,
    SESSION_CLI_PATH,
    TEMPLATE_CLI_PATH,
    TS_DIST_ROOT,
)


class ProjectPathDefaultsTest(unittest.TestCase):
    def test_model_config_defaults_to_root_config_json(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        self.assertEqual(DEFAULT_CONFIG_PATH, project_root / "config.json")

    def test_ts_bridge_defaults_to_current_session_cli(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        options = TsAgentBridgeOptions()

        self.assertEqual(options.project_root, project_root)
        self.assertEqual(options.ts_agent_dir, project_root / "src" / "ts")
        self.assertEqual(
            options.cli_path,
            project_root / "src" / "ts" / "dist" / "langgraph-ts" / "runtime" / "session-cli.js",
        )

    def test_template_bridge_defaults_to_current_template_cli(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        options = TemplateBridgeOptions()

        self.assertEqual(options.project_root, project_root)
        self.assertEqual(options.ts_agent_dir, project_root / "src" / "ts")
        self.assertEqual(
            options.cli_path,
            project_root / "src" / "ts" / "dist" / "langgraph-ts" / "runtime" / "template-cli.js",
        )

    def test_project_paths_point_to_current_runtime_roots(self) -> None:
        project_root = Path(__file__).resolve().parents[1]

        self.assertEqual(PYTHON_ROOT, project_root / "src" / "python")
        self.assertEqual(LANGGRAPH_TS_ROOT, project_root / "src" / "langgraph-ts")
        self.assertEqual(TS_DIST_ROOT, project_root / "src" / "ts" / "dist")
        self.assertEqual(SESSION_CLI_PATH, TS_DIST_ROOT / "langgraph-ts" / "runtime" / "session-cli.js")
        self.assertEqual(TEMPLATE_CLI_PATH, TS_DIST_ROOT / "langgraph-ts" / "runtime" / "template-cli.js")
        self.assertEqual(FRONTEND_INDEX_HTML, project_root / "src" / "frontend" / "dist" / "index.html")


if __name__ == "__main__":
    unittest.main()
