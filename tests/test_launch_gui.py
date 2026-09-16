from __future__ import annotations

import importlib
import os
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4


class LaunchGuiPreflightTest(unittest.TestCase):
    def test_preflight_rejects_stale_ts_dist(self) -> None:
        launch_gui = importlib.import_module("scripts.launch_gui")

        root = Path(".tmp") / f"launch-gui-{uuid4().hex}"
        try:
            ts_root = root / "src" / "ts"
            langgraph_root = root / "src" / "langgraph-ts"
            frontend_dist = root / "src" / "frontend" / "dist"
            src_file = langgraph_root / "runtime" / "graph.ts"
            dist_file = ts_root / "dist" / "langgraph-ts" / "runtime" / "graph.js"
            cli_file = ts_root / "dist" / "langgraph-ts" / "runtime" / "session-cli.js"
            format_cli_file = ts_root / "dist" / "langgraph-ts" / "runtime" / "format-cli.js"
            template_cli_file = ts_root / "dist" / "langgraph-ts" / "runtime" / "template-cli.js"

            (langgraph_root / "runtime").mkdir(parents=True, exist_ok=True)
            (ts_root / "dist" / "langgraph-ts" / "runtime").mkdir(parents=True, exist_ok=True)
            (ts_root / "dist" / "langgraph-ts" / "runtime").mkdir(parents=True, exist_ok=True)
            frontend_dist.mkdir(parents=True, exist_ok=True)

            (ts_root / "package.json").write_text("{}", encoding="utf-8")
            src_file.write_text("// newer source", encoding="utf-8")
            dist_file.write_text("// older dist", encoding="utf-8")
            cli_file.write_text("// cli", encoding="utf-8")
            format_cli_file.write_text("// format cli", encoding="utf-8")
            template_cli_file.write_text("// template cli", encoding="utf-8")
            (frontend_dist / "index.html").write_text("<html></html>", encoding="utf-8")

            src_mtime = dist_file.stat().st_mtime + 5
            dist_mtime = dist_file.stat().st_mtime
            os.utime(src_file, (src_mtime, src_mtime))
            os.utime(dist_file, (dist_mtime, dist_mtime))

            with (
                patch.object(launch_gui, "TS_ROOT", ts_root),
                patch.object(launch_gui, "TS_DIST_ROOT", ts_root / "dist"),
                patch.object(launch_gui, "LANGGRAPH_TS_ROOT", langgraph_root),
                patch.object(launch_gui, "SESSION_CLI_PATH", cli_file),
                patch.object(launch_gui, "FORMAT_CLI_PATH", format_cli_file),
                patch.object(launch_gui, "TEMPLATE_CLI_PATH", template_cli_file),
                patch.object(launch_gui, "FRONTEND_INDEX_HTML", frontend_dist / "index.html"),
                patch.object(launch_gui, "_require_python_module"),
                patch.object(launch_gui, "_require_node"),
                patch.object(launch_gui, "_ensure_model_config"),
            ):
                with self.assertRaises(launch_gui.LaunchCheckError) as ctx:
                    launch_gui.perform_preflight_checks()
        finally:
            shutil.rmtree(root, ignore_errors=True)

        self.assertIn("npm run build", str(ctx.exception))
        self.assertIn("src/langgraph-ts", str(ctx.exception))

    def test_preflight_requires_langgraph_session_cli_dist(self) -> None:
        launch_gui = importlib.import_module("scripts.launch_gui")

        root = Path(".tmp") / f"launch-gui-session-cli-{uuid4().hex}"
        try:
            ts_root = root / "src" / "ts"
            langgraph_root = root / "src" / "langgraph-ts"
            frontend_dist = root / "src" / "frontend" / "dist"
            format_cli = ts_root / "dist" / "langgraph-ts" / "runtime" / "format-cli.js"
            template_cli = ts_root / "dist" / "langgraph-ts" / "runtime" / "template-cli.js"
            langgraph_dist_file = ts_root / "dist" / "langgraph-ts" / "runtime" / "graph.js"
            langgraph_src_file = langgraph_root / "runtime" / "graph.ts"

            (ts_root / "dist" / "langgraph-ts" / "runtime").mkdir(parents=True, exist_ok=True)
            (langgraph_root / "runtime").mkdir(parents=True, exist_ok=True)
            frontend_dist.mkdir(parents=True, exist_ok=True)

            (ts_root / "package.json").write_text("{}", encoding="utf-8")
            format_cli.write_text("// format cli", encoding="utf-8")
            template_cli.write_text("// template cli", encoding="utf-8")
            langgraph_dist_file.write_text("// dist", encoding="utf-8")
            langgraph_src_file.write_text("// src", encoding="utf-8")
            (frontend_dist / "index.html").write_text("<html></html>", encoding="utf-8")

            dist_mtime = langgraph_dist_file.stat().st_mtime
            os.utime(langgraph_src_file, (dist_mtime - 5, dist_mtime - 5))

            with (
                patch.object(launch_gui, "TS_ROOT", ts_root),
                patch.object(launch_gui, "TS_DIST_ROOT", ts_root / "dist"),
                patch.object(launch_gui, "LANGGRAPH_TS_ROOT", langgraph_root),
                patch.object(launch_gui, "SESSION_CLI_PATH", ts_root / "dist" / "langgraph-ts" / "runtime" / "session-cli.js"),
                patch.object(launch_gui, "FORMAT_CLI_PATH", format_cli),
                patch.object(launch_gui, "TEMPLATE_CLI_PATH", template_cli),
                patch.object(launch_gui, "FRONTEND_INDEX_HTML", frontend_dist / "index.html"),
                patch.object(launch_gui, "_require_python_module"),
                patch.object(launch_gui, "_require_node"),
                patch.object(launch_gui, "_ensure_model_config"),
            ):
                with self.assertRaises(launch_gui.LaunchCheckError) as ctx:
                    launch_gui.perform_preflight_checks()
        finally:
            shutil.rmtree(root, ignore_errors=True)

        self.assertIn("session-cli.js", str(ctx.exception))
        self.assertIn("src/ts", str(ctx.exception))

    def test_preflight_requires_langgraph_format_cli_dist(self) -> None:
        launch_gui = importlib.import_module("scripts.launch_gui")

        root = Path(".tmp") / f"launch-gui-format-cli-{uuid4().hex}"
        try:
            ts_root = root / "src" / "ts"
            langgraph_root = root / "src" / "langgraph-ts"
            frontend_dist = root / "src" / "frontend" / "dist"
            session_cli = ts_root / "dist" / "langgraph-ts" / "runtime" / "session-cli.js"
            template_cli = ts_root / "dist" / "langgraph-ts" / "runtime" / "template-cli.js"
            langgraph_dist_file = ts_root / "dist" / "langgraph-ts" / "runtime" / "graph.js"
            langgraph_src_file = langgraph_root / "runtime" / "graph.ts"

            (ts_root / "dist" / "langgraph-ts" / "runtime").mkdir(parents=True, exist_ok=True)
            (langgraph_root / "runtime").mkdir(parents=True, exist_ok=True)
            frontend_dist.mkdir(parents=True, exist_ok=True)

            (ts_root / "package.json").write_text("{}", encoding="utf-8")
            session_cli.write_text("// session cli", encoding="utf-8")
            template_cli.write_text("// template cli", encoding="utf-8")
            langgraph_dist_file.write_text("// dist", encoding="utf-8")
            langgraph_src_file.write_text("// src", encoding="utf-8")
            (frontend_dist / "index.html").write_text("<html></html>", encoding="utf-8")

            dist_mtime = langgraph_dist_file.stat().st_mtime
            os.utime(langgraph_src_file, (dist_mtime - 5, dist_mtime - 5))

            with (
                patch.object(launch_gui, "TS_ROOT", ts_root),
                patch.object(launch_gui, "TS_DIST_ROOT", ts_root / "dist"),
                patch.object(launch_gui, "LANGGRAPH_TS_ROOT", langgraph_root),
                patch.object(launch_gui, "SESSION_CLI_PATH", session_cli),
                patch.object(launch_gui, "FORMAT_CLI_PATH", ts_root / "dist" / "langgraph-ts" / "runtime" / "format-cli.js"),
                patch.object(launch_gui, "TEMPLATE_CLI_PATH", template_cli),
                patch.object(launch_gui, "FRONTEND_INDEX_HTML", frontend_dist / "index.html"),
                patch.object(launch_gui, "_require_python_module"),
                patch.object(launch_gui, "_require_node"),
                patch.object(launch_gui, "_ensure_model_config"),
            ):
                with self.assertRaises(launch_gui.LaunchCheckError) as ctx:
                    launch_gui.perform_preflight_checks()
        finally:
            shutil.rmtree(root, ignore_errors=True)

        self.assertIn("format-cli.js", str(ctx.exception))
        self.assertIn("src/ts", str(ctx.exception))

    def test_preflight_does_not_require_frontend_dist_index(self) -> None:
        launch_gui = importlib.import_module("scripts.launch_gui")

        root = Path(".tmp") / f"launch-gui-frontend-dist-{uuid4().hex}"
        try:
            ts_root = root / "src" / "ts"
            langgraph_root = root / "src" / "langgraph-ts"
            frontend_dist = root / "src" / "frontend" / "dist"
            session_cli = ts_root / "dist" / "langgraph-ts" / "runtime" / "session-cli.js"
            format_cli = ts_root / "dist" / "langgraph-ts" / "runtime" / "format-cli.js"
            template_cli = ts_root / "dist" / "langgraph-ts" / "runtime" / "template-cli.js"
            langgraph_dist_file = ts_root / "dist" / "langgraph-ts" / "runtime" / "graph.js"
            langgraph_src_file = langgraph_root / "runtime" / "graph.ts"

            session_cli.parent.mkdir(parents=True, exist_ok=True)
            format_cli.parent.mkdir(parents=True, exist_ok=True)
            langgraph_src_file.parent.mkdir(parents=True, exist_ok=True)
            frontend_dist.mkdir(parents=True, exist_ok=True)

            (ts_root / "package.json").write_text("{}", encoding="utf-8")
            session_cli.write_text("// cli", encoding="utf-8")
            format_cli.write_text("// format cli", encoding="utf-8")
            template_cli.write_text("// template cli", encoding="utf-8")
            langgraph_dist_file.write_text("// dist", encoding="utf-8")
            langgraph_src_file.write_text("// src", encoding="utf-8")

            dist_mtime = langgraph_dist_file.stat().st_mtime
            os.utime(langgraph_src_file, (dist_mtime - 5, dist_mtime - 5))

            with (
                patch.object(launch_gui, "TS_ROOT", ts_root),
                patch.object(launch_gui, "TS_DIST_ROOT", ts_root / "dist"),
                patch.object(launch_gui, "LANGGRAPH_TS_ROOT", langgraph_root),
                patch.object(launch_gui, "SESSION_CLI_PATH", session_cli),
                patch.object(launch_gui, "FORMAT_CLI_PATH", format_cli),
                patch.object(launch_gui, "TEMPLATE_CLI_PATH", template_cli),
                patch.object(launch_gui, "FRONTEND_INDEX_HTML", frontend_dist / "index.html"),
                patch.object(launch_gui, "_require_python_module"),
                patch.object(launch_gui, "_require_node"),
                patch.object(launch_gui, "_ensure_model_config"),
            ):
                launch_gui.perform_preflight_checks()
        finally:
            shutil.rmtree(root, ignore_errors=True)

        self.assertTrue(True)


if __name__ == "__main__":
    unittest.main()
