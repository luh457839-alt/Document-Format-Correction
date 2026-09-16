from __future__ import annotations

import importlib
import unittest
from pathlib import Path


CURRENT_PYTHON_HOST_PATHS = [
    "src/python/__init__.py",
    "src/python/api/__init__.py",
    "src/python/api/langgraph_format_bridge.py",
    "src/python/api/python_tool_runner.py",
    "src/python/api/template_bridge.py",
    "src/python/api/ts_agent_bridge.py",
    "src/python/core/__init__.py",
    "src/python/core/context_regex.py",
    "src/python/core/model_config.py",
    "src/python/core/project_paths.py",
    "src/python/core/universal_docx_parser.py",
    "src/python/gui/__init__.py",
    "src/python/gui/web_api.py",
    "src/python/webapp/__init__.py",
    "src/python/webapp/api_client.py",
    "src/python/webapp/gradio_app.py",
    "src/python/tools/__init__.py",
    "src/python/tools/docx_observation_tool.py",
]


class LegacyCleanupTest(unittest.TestCase):
    def test_api_package_only_exposes_ts_bridge_chain(self) -> None:
        api_module = importlib.import_module("src.python.api")

        self.assertFalse(hasattr(api_module, "AgentMemoryAPI"))
        self.assertFalse(hasattr(api_module, "LocalChatAPI"))
        self.assertFalse(hasattr(api_module, "run_ts_agent"))
        self.assertFalse(hasattr(api_module, "run_ts_agent_command"))
        self.assertTrue(hasattr(api_module, "create_session"))
        self.assertTrue(hasattr(api_module, "list_sessions"))
        self.assertTrue(hasattr(api_module, "submit_agent_turn"))
        self.assertTrue(hasattr(api_module, "attach_document"))
        self.assertTrue(hasattr(api_module, "get_session_state"))
        self.assertTrue(hasattr(api_module, "update_session_title"))
        self.assertTrue(hasattr(api_module, "delete_session"))

    def test_core_package_no_longer_exports_legacy_context_chain(self) -> None:
        core_module = importlib.import_module("src.python.core")

        self.assertFalse(hasattr(core_module, "AgentRuntime"))
        self.assertFalse(hasattr(core_module, "ContextAssembler"))
        self.assertFalse(hasattr(core_module, "StateSynchronizer"))
        self.assertTrue(hasattr(core_module, "UniversalDocxParser"))

    def test_legacy_python_modules_are_removed(self) -> None:
        legacy_modules = [
            "api.agent_memory_api",
            "api.local_chat_api",
            "core.agent_runtime",
            "core.context_assembler",
            "core.state_synchronizer",
            "src.python.api.agent_memory_api",
            "src.python.api.local_chat_api",
            "src.python.core.agent_runtime",
            "src.python.core.context_assembler",
            "src.python.core.state_synchronizer",
            "memory",
            "memory.loader",
            "memory.manager",
        ]

        for module_name in legacy_modules:
            with self.assertRaises(ModuleNotFoundError, msg=module_name):
                importlib.import_module(module_name)

    def test_readme_describes_current_runtime_boundaries(self) -> None:
        readme = Path("README.md").read_text(encoding="utf-8")

        for expected in [
            "src/python/",
            "src/ts/dist/langgraph-ts/runtime/session-cli.js",
            "src/ts/dist/langgraph-ts/runtime/format-cli.js",
            "src/ts/dist/langgraph-ts/runtime/template-cli.js",
            "src/langgraph-ts/",
            "src/ts/",
            "src/python/webapp/",
        ]:
            with self.subTest(expected=expected):
                self.assertIn(expected, readme)
        self.assertNotIn("api/agent_memory_api.py", readme)
        self.assertNotIn("api/local_chat_api.py", readme)
        self.assertNotIn("memory/", readme)
        self.assertNotIn("scripts/init_db.py", readme)
        self.assertNotIn("archive/legacy/` 只保留迁移参考价值，不再定义当前行为", readme)
        self.assertNotIn("archive/legacy/python-host/", readme)
        self.assertNotIn("src/ts/dist/runtime/cli.js", readme)
        self.assertNotIn("src/ts/dist/templates/template-cli.js", readme)
        self.assertNotIn("src/ts/src", readme)
        self.assertNotIn("archive/legacy/frontend/store/useChatStore.ts", readme)
        self.assertNotIn("archive/legacy/ts-runtime/src/runtime/session-service.ts", readme)
        self.assertNotIn("archive/legacy/ts-runtime/src/runtime/engine.ts", readme)

    def test_project_details_describes_current_source_boundaries(self) -> None:
        details = Path("docs/项目详情.md").read_text(encoding="utf-8")

        for expected in [
            "src/python/api/ts_agent_bridge.py",
            "src/python/api/langgraph_format_bridge.py",
            "src/python/api/template_bridge.py",
            "src/langgraph-ts/runtime/session-cli.ts",
            "src/langgraph-ts/runtime/format-cli.ts",
            "src/langgraph-ts/runtime/template-cli.ts",
            "src/python/webapp/api_client.py",
            "下一步优化路线",
        ]:
            with self.subTest(expected=expected):
                self.assertIn(expected, details)
        self.assertNotIn("archive/legacy/python-host/python/api/ts_agent_bridge.py", details)
        self.assertNotIn("src/ts/dist/runtime/cli.js", details)
        self.assertNotIn("src/ts/dist/templates/template-cli.js", details)
        self.assertNotIn("目录：`src/ts/src/`", details)

    def test_legacy_chat_window_entry_is_removed(self) -> None:
        self.assertFalse(Path("src/python/gui/chat_window.py").exists())
        self.assertFalse(Path("src/python/gui/web_window.py").exists())

    def test_runtime_source_directories_match_current_architecture(self) -> None:
        self.assertTrue(Path("src/python/gui/web_api.py").exists())
        self.assertTrue(Path("src/python/api/ts_agent_bridge.py").exists())
        self.assertTrue(Path("src/python/api/template_bridge.py").exists())
        self.assertTrue(Path("src/python/api/langgraph_format_bridge.py").exists())
        self.assertFalse(Path("src/frontend/package.json").exists())
        self.assertTrue(Path("src/langgraph-ts").exists())
        self.assertFalse(Path("src/ts/src").exists())

    def test_current_python_host_files_exist(self) -> None:
        for relative_path in CURRENT_PYTHON_HOST_PATHS:
            with self.subTest(path=relative_path):
                self.assertTrue(Path(relative_path).exists())

    def test_runtime_code_no_longer_references_legacy_host_or_old_clis(self) -> None:
        forbidden = [
            "archive/legacy/python-host",
            "load_all",
            "dist/runtime/cli.js",
            "dist/templates/template-cli.js",
        ]
        roots = [Path("scripts"), Path("src")]
        ignored_parts = {"archive", "dist", "node_modules", "__pycache__", "tests"}
        text_files = [
            path
            for root in roots
            for path in root.rglob("*")
            if path.is_file()
            and path.suffix in {".py", ".ts", ".tsx", ".js", ".jsx", ".md"}
            and not ignored_parts.intersection(path.parts)
        ]
        for path in text_files:
            text = path.read_text(encoding="utf-8", errors="ignore")
            for pattern in forbidden:
                with self.subTest(path=str(path), pattern=pattern):
                    self.assertNotIn(pattern, text)

    def test_gitignore_excludes_root_node_modules(self) -> None:
        gitignore = Path(".gitignore").read_text(encoding="utf-8").splitlines()

        self.assertIn("node_modules/", gitignore)


if __name__ == "__main__":
    unittest.main()
