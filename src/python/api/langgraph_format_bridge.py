from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..core.model_config import build_ts_agent_env, load_model_config
from ..core.project_paths import PROJECT_ROOT, TMP_DIR
from .runtime_contracts import validate_runtime_payload

_DEFAULT_TIMEOUT = object()


class LangGraphFormatBridgeError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        diagnostics: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.diagnostics = diagnostics or []


class LangGraphFormatBridgeTimeout(LangGraphFormatBridgeError):
    pass


@dataclass
class LangGraphFormatBridgeOptions:
    node_command: str = "node"
    timeout_sec: float | None = 90.0
    project_root: Path = PROJECT_ROOT
    ts_agent_dirname: str = "src/ts"
    cli_rel_path: str = "dist/langgraph-ts/runtime/format-cli.js"
    test_model_steps: list[dict[str, Any]] | None = None
    extra_env: dict[str, str] = field(default_factory=dict)
    event_db_path: Path | str | None = None
    run_id: str | None = None
    event_persistence: str | bool | None = None

    @property
    def ts_agent_dir(self) -> Path:
        return self.project_root / self.ts_agent_dirname

    @property
    def cli_path(self) -> Path:
        return self.ts_agent_dir / self.cli_rel_path


def run_langgraph_format(
    document_path: str,
    prompt: str,
    *,
    timeout_sec: float | None | object = _DEFAULT_TIMEOUT,
    output_path: str | None = None,
    options: LangGraphFormatBridgeOptions | None = None,
) -> dict[str, Any]:
    normalized_document_path = str(document_path).strip()
    normalized_prompt = str(prompt).strip()
    if not normalized_document_path:
        raise LangGraphFormatBridgeError(
            "E_LANGGRAPH_FORMAT_INPUT_INVALID: document_path is required.",
            code="E_LANGGRAPH_FORMAT_INPUT_INVALID",
        )
    if not normalized_prompt:
        raise LangGraphFormatBridgeError(
            "E_LANGGRAPH_FORMAT_INPUT_INVALID: prompt is required.",
            code="E_LANGGRAPH_FORMAT_INPUT_INVALID",
        )

    opts = options or _load_default_bridge_options()
    effective_timeout = opts.timeout_sec if timeout_sec is _DEFAULT_TIMEOUT else timeout_sec
    request_payload: dict[str, Any] = {
        "thread_id": f"format-{uuid4().hex}",
        "document_path": str(Path(normalized_document_path).resolve()),
        "user_message": normalized_prompt,
    }
    if output_path:
        request_payload["output_path"] = str(Path(str(output_path).strip()).resolve())
    if opts.test_model_steps is not None:
        request_payload["test_model_steps"] = opts.test_model_steps
    _add_runtime_event_options(request_payload, opts)
    return _run_cli_request(request_payload, effective_timeout, opts)


def replay_runtime_events(
    run_id: str,
    *,
    after_seq: int | None = None,
    timeout_sec: float | None | object = _DEFAULT_TIMEOUT,
    options: LangGraphFormatBridgeOptions | None = None,
) -> dict[str, Any]:
    """Replay persisted RuntimeEvent records through the format CLI boundary."""
    normalized_run_id = str(run_id).strip()
    if not normalized_run_id:
        raise LangGraphFormatBridgeError(
            "E_LANGGRAPH_FORMAT_REPLAY_INVALID: run_id is required.",
            code="E_LANGGRAPH_FORMAT_REPLAY_INVALID",
        )
    opts = options or _load_default_bridge_options()
    effective_timeout = opts.timeout_sec if timeout_sec is _DEFAULT_TIMEOUT else timeout_sec
    request_payload: dict[str, Any] = {"type": "replay_events", "runId": normalized_run_id}
    if after_seq is not None:
        request_payload["afterSeq"] = int(after_seq)
    _add_runtime_event_options(request_payload, opts)
    return _run_cli_request(request_payload, effective_timeout, opts)


def _run_cli_request(
    request_payload: dict[str, Any],
    effective_timeout: float | None,
    opts: LangGraphFormatBridgeOptions,
) -> dict[str, Any]:
    if not opts.cli_path.exists():
        raise LangGraphFormatBridgeError(
            f"E_LANGGRAPH_FORMAT_CLI_NOT_FOUND: format CLI not found: {opts.cli_path}. "
            "Run `npm run build` in `src/ts` first.",
            code="E_LANGGRAPH_FORMAT_CLI_NOT_FOUND",
        )

    temp_root = TMP_DIR if opts.project_root == PROJECT_ROOT else opts.project_root / ".tmp"
    temp_root.mkdir(parents=True, exist_ok=True)

    temp_path = temp_root / f"langgraph-format-bridge-{uuid4().hex}"
    temp_path.mkdir(parents=True, exist_ok=False)
    try:
        input_json = temp_path / "input.json"
        output_json = temp_path / "output.json"
        input_json.write_text(json.dumps(request_payload, ensure_ascii=False), encoding="utf-8")

        cmd = [
            opts.node_command,
            str(opts.cli_path),
            "--input-json",
            str(input_json),
            "--output-json",
            str(output_json),
        ]
        try:
            completed = subprocess.run(
                cmd,
                cwd=str(opts.ts_agent_dir),
                env=_build_subprocess_env(opts.extra_env),
                text=True,
                capture_output=True,
                timeout=effective_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            timeout_text = "unknown" if effective_timeout is None else f"{float(effective_timeout):.1f}s"
            raise LangGraphFormatBridgeTimeout(
                f"E_LANGGRAPH_FORMAT_TIMEOUT: format execution timed out after {timeout_text}.",
                code="E_LANGGRAPH_FORMAT_TIMEOUT",
            ) from exc
        except OSError as exc:
            raise LangGraphFormatBridgeError(
                f"E_LANGGRAPH_FORMAT_START_FAILED: failed to start format CLI process: {exc}",
                code="E_LANGGRAPH_FORMAT_START_FAILED",
            ) from exc

        output_data, output_error = _try_read_output_json(output_json)
        diagnostics = _extract_diagnostics(output_data)
        if completed.returncode != 0:
            code, message = _read_cli_error(output_data, output_error, completed.returncode)
            stderr_preview = (completed.stderr or "").strip()[:300]
            if stderr_preview:
                message = f"{message} stderr={stderr_preview}"
            raise LangGraphFormatBridgeError(f"{code}: {message}", code=code, diagnostics=diagnostics)
        if output_error is not None:
            code, message = output_error
            raise LangGraphFormatBridgeError(f"{code}: {message}", code=code, diagnostics=diagnostics)
        if not isinstance(output_data, dict):
            raise LangGraphFormatBridgeError(
                "E_LANGGRAPH_FORMAT_OUTPUT_INVALID_SHAPE: format CLI output must be a JSON object.",
                code="E_LANGGRAPH_FORMAT_OUTPUT_INVALID_SHAPE",
                diagnostics=diagnostics,
            )
        try:
            validate_runtime_payload(output_data)
        except ValueError as exc:
            raise LangGraphFormatBridgeError(
                f"E_LANGGRAPH_FORMAT_OUTPUT_INVALID_CONTRACT: {exc}",
                code="E_LANGGRAPH_FORMAT_OUTPUT_INVALID_CONTRACT",
                diagnostics=diagnostics,
            ) from exc
        return output_data
    finally:
        shutil.rmtree(temp_path, ignore_errors=True)


def _try_read_output_json(output_json: Path) -> tuple[dict[str, Any] | None, tuple[str, str] | None]:
    if not output_json.exists():
        return None, ("E_LANGGRAPH_FORMAT_OUTPUT_MISSING", "format CLI did not produce output JSON.")
    try:
        parsed = json.loads(output_json.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, ("E_LANGGRAPH_FORMAT_OUTPUT_INVALID_JSON", f"invalid format CLI output JSON: {exc}")
    if not isinstance(parsed, dict):
        return None, ("E_LANGGRAPH_FORMAT_OUTPUT_INVALID_SHAPE", "format CLI output JSON root must be object.")
    return parsed, None


def _read_cli_error(
    output_data: dict[str, Any] | None,
    output_error: tuple[str, str] | None,
    returncode: int,
) -> tuple[str, str]:
    if isinstance(output_data, dict) and isinstance(output_data.get("error"), dict):
        error = output_data["error"]
        return (
            str(error.get("code") or "E_LANGGRAPH_FORMAT_CLI_EXIT_NONZERO"),
            str(error.get("message") or "format CLI failed."),
        )
    if output_error is not None:
        return "E_LANGGRAPH_FORMAT_CLI_EXIT_NONZERO", output_error[1]
    return "E_LANGGRAPH_FORMAT_CLI_EXIT_NONZERO", f"format CLI exited with code {returncode}."


def _extract_diagnostics(output_data: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(output_data, dict):
        return []
    response = output_data.get("response") if isinstance(output_data.get("response"), dict) else {}
    runtime_outcome = response.get("runtimeOutcome") if isinstance(response.get("runtimeOutcome"), dict) else {}
    candidates = [runtime_outcome.get("diagnostics"), response.get("diagnostics"), response.get("runtimeDiagnostics")]
    state = response.get("state")
    if isinstance(state, dict):
        candidates.append(state.get("diagnostics"))
    diagnostics: list[dict[str, Any]] = []
    for candidate in candidates:
        if isinstance(candidate, list):
            diagnostics.extend([dict(item) for item in candidate if isinstance(item, dict)])
    return diagnostics


def _build_subprocess_env(extra_env: dict[str, str]) -> dict[str, str]:
    env = dict(os.environ)
    env.update(build_ts_agent_env(load_model_config()))
    env.update(extra_env)
    return env


def _add_runtime_event_options(request_payload: dict[str, Any], opts: LangGraphFormatBridgeOptions) -> None:
    if opts.event_db_path is not None:
        request_payload["eventDbPath"] = str(Path(opts.event_db_path).resolve())
    if opts.run_id is not None and str(opts.run_id).strip():
        request_payload["runId"] = str(opts.run_id).strip()
    if opts.event_persistence is not None:
        value = opts.event_persistence
        request_payload["eventPersistence"] = ("enabled" if value else "disabled") if isinstance(value, bool) else str(value)


def _load_default_bridge_options() -> LangGraphFormatBridgeOptions:
    config = load_model_config()
    timeout_ms = config.planner.sync_request_timeout_ms
    timeout_sec = float(timeout_ms) / 1000.0 if timeout_ms is not None else None
    return LangGraphFormatBridgeOptions(timeout_sec=timeout_sec)


__all__ = [
    "run_langgraph_format",
    "replay_runtime_events",
    "replay_format_runtime_events",
    "LangGraphFormatBridgeError",
    "LangGraphFormatBridgeTimeout",
    "LangGraphFormatBridgeOptions",
]

replay_format_runtime_events = replay_runtime_events
