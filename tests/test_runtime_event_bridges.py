from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from src.python.api.langgraph_format_bridge import (
    LangGraphFormatBridgeOptions,
    replay_runtime_events as replay_format_runtime_events,
    run_langgraph_format,
)
from src.python.api.template_bridge import (
    TemplateBridgeOptions,
    replay_runtime_events as replay_template_runtime_events,
    run_template_job,
)
from src.python.api.ts_agent_bridge import TsAgentBridgeOptions, create_session, prune_runtime_events


class RuntimeEventBridgeTest(unittest.TestCase):
    def _root(self, name: str, cli_name: str) -> Path:
        root = Path(".tmp") / f"runtime-event-bridge-{name}-{uuid4().hex}"
        cli = root / "src" / "ts" / "dist" / "langgraph-ts" / "runtime"
        cli.mkdir(parents=True, exist_ok=True)
        (cli / cli_name).write_text("// mock", encoding="utf-8")
        return root

    def tearDown(self) -> None:
        for path in getattr(self, "_roots", []):
            shutil.rmtree(path, ignore_errors=True)

    def _track(self, root: Path) -> Path:
        if not hasattr(self, "_roots"):
            self._roots = []
        self._roots.append(root)
        return root

    @staticmethod
    def _fake_run(expected: dict):
        def fake_run(*args, **kwargs):  # noqa: ANN001
            input_path = Path(args[0][3])
            output_path = Path(args[0][5])
            payload = json.loads(input_path.read_text(encoding="utf-8"))
            for key, value in expected.items():
                actual = payload
                for part in key.split("."):
                    actual = actual[part]
                if actual != value:
                    raise AssertionError(f"{key}: expected {value!r}, got {actual!r}")
            output_path.write_text(json.dumps({"events": []}), encoding="utf-8")
            return SimpleNamespace(returncode=0, stderr="")

        return fake_run

    def test_format_runtime_options_are_forwarded(self) -> None:
        root = self._track(self._root("format", "format-cli.js"))
        document = root / "input.docx"
        document.write_bytes(b"PK")
        options = LangGraphFormatBridgeOptions(
            project_root=root,
            event_db_path=root / "runtime.sqlite",
            run_id="run-format",
            event_persistence="disabled",
        )
        expected = {
            "eventDbPath": str((root / "runtime.sqlite").resolve()),
            "runId": "run-format",
            "eventPersistence": "disabled",
        }
        with patch(
            "src.python.api.langgraph_format_bridge.subprocess.run",
            side_effect=self._fake_run(expected),
        ):
            run_langgraph_format("input.docx", "format", options=options)

    def test_template_runtime_options_are_forwarded(self) -> None:
        root = self._track(self._root("template", "template-cli.js"))
        options = TemplateBridgeOptions(
            project_root=root,
            event_db_path=root / "runtime.sqlite",
            run_id="run-template",
            event_persistence="enabled",
        )
        expected = {
            "eventDbPath": str((root / "runtime.sqlite").resolve()),
            "runId": "run-template",
            "eventPersistence": "enabled",
        }
        with patch(
            "src.python.api.template_bridge.subprocess.run",
            side_effect=self._fake_run(expected),
        ):
            run_template_job("input.docx", "template.json", options=options)

    def test_format_replay_wrapper_sends_replay_command(self) -> None:
        root = self._track(self._root("format-replay", "format-cli.js"))
        options = LangGraphFormatBridgeOptions(project_root=root, event_db_path=root / "events.sqlite")
        expected = {
            "type": "replay_events",
            "runId": "run-format",
            "afterSeq": 3,
            "eventDbPath": str((root / "events.sqlite").resolve()),
        }
        with patch(
            "src.python.api.langgraph_format_bridge.subprocess.run",
            side_effect=self._fake_run(expected),
        ):
            replay_format_runtime_events("run-format", after_seq=3, options=options)

    def test_template_replay_wrapper_sends_replay_command(self) -> None:
        root = self._track(self._root("template-replay", "template-cli.js"))
        options = TemplateBridgeOptions(project_root=root, event_db_path=root / "events.sqlite")
        expected = {
            "type": "replay_events",
            "runId": "run-template",
            "afterSeq": 2,
            "eventDbPath": str((root / "events.sqlite").resolve()),
        }
        with patch(
            "src.python.api.template_bridge.subprocess.run",
            side_effect=self._fake_run(expected),
        ):
            replay_template_runtime_events("run-template", after_seq=2, options=options)

    def test_session_runtime_options_are_forwarded(self) -> None:
        root = self._track(self._root("session", "session-cli.js"))
        options = TsAgentBridgeOptions(
            project_root=root,
            event_db_path=root / "events.sqlite",
            run_id="run-session",
            event_persistence="disabled",
        )
        expected = {
            "runtimeOptions.eventDbPath": str((root / "events.sqlite").resolve()),
            "runtimeOptions.runId": "run-session",
            "runtimeOptions.eventPersistence": "disabled",
        }
        with patch(
            "src.python.api.ts_agent_bridge.subprocess.run",
            side_effect=self._fake_run(expected),
        ):
            create_session("session", options=options)

    def test_session_event_prune_wrapper_sends_cutoff(self) -> None:
        root = self._track(self._root("session-prune", "session-cli.js"))
        options = TsAgentBridgeOptions(project_root=root, event_db_path=root / "events.sqlite")
        expected = {
            "command.type": "prune_events",
            "command.before": "2026-02-01T00:00:00.000Z",
            "runtimeOptions.eventDbPath": str((root / "events.sqlite").resolve()),
        }
        with patch(
            "src.python.api.ts_agent_bridge.subprocess.run",
            side_effect=self._fake_run(expected),
        ):
            prune_runtime_events("2026-02-01T00:00:00.000Z", options=options)


if __name__ == "__main__":
    unittest.main()
