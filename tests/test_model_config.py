from __future__ import annotations

import json
import shutil
import unittest
from unittest import mock
from pathlib import Path
from uuid import uuid4

from src.python.core.model_config import collect_model_config_warnings, build_ts_agent_env, load_model_config


class ModelConfigCompatibilityTest(unittest.TestCase):
    def test_load_model_config_migrates_legacy_local_defaults_to_auto_compat(self) -> None:
        root = Path(".tmp") / f"model-config-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            config_path = root / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "chat": {
                            "base_url": "http://localhost:8080/v1",
                            "api_key": "sk-local",
                            "model": "gemma-4",
                        },
                        "planner": {
                            "base_url": "http://localhost:8080/v1",
                            "api_key": "sk-local",
                            "model": "gemma-4",
                            "timeout_ms": 30000,
                            "max_retries": 0,
                            "temperature": 0.0,
                            "use_json_schema": True,
                            "schema_strict": True,
                        },
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            loaded = load_model_config(config_path)

            self.assertEqual(loaded.planner.compat_mode, "auto")
            self.assertIsNone(loaded.planner.runtime_mode)
            self.assertIsNone(loaded.planner.timeout_ms)
            self.assertEqual(loaded.planner.step_timeout_ms, 60000)
            self.assertIsNone(loaded.planner.task_timeout_ms)
            self.assertIsNone(loaded.planner.python_tool_timeout_ms)
            self.assertEqual(loaded.planner.max_turns, 24)
            self.assertEqual(loaded.planner.sync_request_timeout_ms, 300000)
            self.assertIsNone(loaded.planner.use_json_schema)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_build_ts_agent_env_exports_compatibility_fields(self) -> None:
        root = Path(".tmp") / f"model-config-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            config_path = root / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "chat": {
                            "base_url": "https://api.openai.com/v1",
                            "api_key": "sk-remote",
                            "model": "gpt-4o-mini",
                        },
                        "planner": {
                            "base_url": "https://api.openai.com/v1",
                            "api_key": "sk-remote",
                            "model": "gpt-4o-mini",
                            "compat_mode": "strict",
                            "runtime_mode": "react_loop",
                            "timeout_ms": 45000,
                            "step_timeout_ms": 61000,
                            "task_timeout_ms": 180000,
                            "python_tool_timeout_ms": 62000,
                            "max_turns": 32,
                            "sync_request_timeout_ms": 420000,
                            "max_retries": 1,
                            "temperature": 0.2,
                            "use_json_schema": True,
                            "schema_strict": True,
                        },
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            loaded = load_model_config(config_path)
            env = build_ts_agent_env(loaded)

            self.assertEqual(env["TS_AGENT_PLANNER_COMPAT_MODE"], "strict")
            self.assertEqual(env["TS_AGENT_PLANNER_RUNTIME_MODE"], "react_loop")
            self.assertEqual(env["TS_AGENT_PLANNER_TIMEOUT_MS"], "45000")
            self.assertEqual(env["TS_AGENT_STEP_TIMEOUT_MS"], "61000")
            self.assertEqual(env["TS_AGENT_TASK_TIMEOUT_MS"], "180000")
            self.assertEqual(env["TS_AGENT_PYTHON_TOOL_TIMEOUT_MS"], "62000")
            self.assertEqual(env["TS_AGENT_MAX_TURNS"], "32")
            self.assertEqual(env["TS_AGENT_SYNC_REQUEST_TIMEOUT_MS"], "420000")
            self.assertEqual(env["TS_AGENT_PLANNER_USE_JSON_SCHEMA"], "true")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_memory_config_defaults_disabled_and_exports_overrideable_root(self) -> None:
        root = Path(".tmp") / f"model-config-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            config_path = root / "config.json"
            config_path.write_text(
                json.dumps({"chat": {}, "planner": {}, "memory": {"enabled": True}}, ensure_ascii=False),
                encoding="utf-8",
            )
            loaded = load_model_config(config_path)
            self.assertTrue(loaded.memory.enabled)
            with mock.patch.dict("os.environ", {"DFC_MEMORY_ROOT": str(root / "override-memory")}, clear=False):
                env = build_ts_agent_env(loaded)
            self.assertEqual(env["DFC_MEMORY_ENABLED"], "1")
            self.assertEqual(env["DFC_MEMORY_ROOT"], str((root / "override-memory").resolve()))
            self.assertEqual(load_model_config(root / "default.json").memory.enabled, False)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_collect_model_config_warnings_reports_mismatched_hosts_and_non_v1_urls(self) -> None:
        root = Path(".tmp") / f"model-config-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            config_path = root / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "chat": {
                            "base_url": "https://chat.example/v1",
                            "api_key": "sk-chat",
                            "model": "gpt",
                        },
                        "planner": {
                            "base_url": "https://planner.example/api",
                            "api_key": "sk-planner",
                            "model": "gpt",
                        },
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            loaded = load_model_config(config_path)
            warnings = collect_model_config_warnings(loaded)

            codes = {warning["code"] for warning in warnings}
            self.assertIn("planner_chat_host_mismatch", codes)
            self.assertIn("base_url_not_openai_compatible", codes)
            self.assertNotIn("sk-planner", json.dumps(warnings, ensure_ascii=False))
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
