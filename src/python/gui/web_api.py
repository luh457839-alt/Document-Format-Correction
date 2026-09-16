from __future__ import annotations

import json
import mimetypes
import os
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from email import policy
from email.message import Message
from email.parser import BytesParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlparse
from uuid import uuid4

from ..api.ts_agent_bridge import (
    TsAgentBridgeError,
    TsAgentBridgeTimeout,
    attach_document,
    create_session,
    delete_session,
    get_turn_run_status,
    get_session_state,
    list_sessions,
    replay_runtime_events,
    submit_agent_turn,
    update_session_title,
)
from ..api.langgraph_format_bridge import (
    LangGraphFormatBridgeError,
    LangGraphFormatBridgeTimeout,
    run_langgraph_format,
)
from ..api.template_bridge import (
    TemplateBridgeError,
    TemplateBridgeTimeout,
    run_template_job,
)
from ..core.model_config import collect_model_config_warnings, load_model_config, save_model_config
from ..core.project_paths import FRONTEND_DIST_DIR, OUTPUT_DIR, PROJECT_ROOT, TMP_DIR


@dataclass(frozen=True)
class WebApiConfig:
    host: str = "127.0.0.1"
    port: int = 0
    front_dist_dir: Path = FRONTEND_DIST_DIR
    upload_dir: Path = TMP_DIR / "web_uploads"
    templates_dir: Path = PROJECT_ROOT / "templates"
    output_dir: Path = OUTPUT_DIR
    sync_request_timeout_sec: float | None = None


class RuntimeDiagnosticFailure(RuntimeError):
    def __init__(self, code: str, message: str, diagnostics: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.diagnostics = diagnostics


class FormatOutputFailure(RuntimeError):
    def __init__(self, message: str, output_path: str | None = None) -> None:
        super().__init__(message)
        self.code = "E_OUTPUT_NOT_FOUND"
        self.message = message
        self.output_path = output_path

    def to_error_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"message": self.message, "code": self.code}
        if self.output_path:
            payload["outputPath"] = self.output_path
        return payload


@dataclass
class TurnJobRecord:
    job_id: str
    session_id: str
    content: str
    accepted_at: int
    updated_at: int
    status: str = "queued"
    summary: str = "已受理，等待 TS Agent 开始处理"
    steps: list[dict[str, Any]] | None = None
    error: dict[str, Any] | None = None
    warnings: list[dict[str, Any]] | None = None
    turn_run_id: str | None = None
    output_path: str | None = None
    session_payload: dict[str, Any] | None = None
    worker: threading.Thread | None = None
    lock: threading.Lock | None = None

    def snapshot(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "jobId": self.job_id,
            "sessionId": self.session_id,
            "turnRunId": self.turn_run_id,
            "status": self.status,
            "acceptedAt": self.accepted_at,
            "updatedAt": self.updated_at,
            "summary": self.summary,
            "steps": list(self.steps or []),
            "error": dict(self.error) if isinstance(self.error, dict) else None,
        }
        if self.warnings:
            payload["warnings"] = list(self.warnings)
        if self.output_path:
            payload["outputPath"] = self.output_path
        return payload


class TurnJobRegistry:
    def __init__(self, status_timeout_sec: float, fetch_session: Callable[[str], dict[str, Any]]) -> None:
        self._status_timeout_sec = status_timeout_sec
        self._fetch_session = fetch_session
        self._jobs: dict[str, TurnJobRecord] = {}
        self._lock = threading.Lock()

    def create_job(self, session_id: str, content: str) -> TurnJobRecord:
        now = int(threading.get_native_id() or 0)
        accepted_at = int(time.time() * 1000)
        record = TurnJobRecord(
            job_id=f"job-{uuid4().hex[:10]}",
            session_id=session_id,
            content=content,
            accepted_at=accepted_at,
            updated_at=accepted_at,
            steps=[{"id": "submit_turn", "title": "提交 TS Agent", "status": "queued"}],
            lock=threading.Lock(),
        )
        worker = threading.Thread(target=self._run_job, args=(record,), daemon=True, name=f"turn-job-{now}")
        record.worker = worker
        with self._lock:
            self._jobs[record.job_id] = record
        worker.start()
        return record

    def get_job(self, session_id: str, job_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        with self._lock:
            record = self._jobs.get(job_id)
        if record is None or record.session_id != session_id:
            raise KeyError(job_id)
        turn_run = self._refresh_from_turn_run(record)
        with (record.lock or threading.Lock()):
            snapshot = record.snapshot()
            if isinstance(turn_run, dict):
                snapshot["turnRunId"] = str(turn_run.get("turnRunId") or snapshot.get("turnRunId") or "")
                if not (
                    snapshot["status"] == "failed"
                    and isinstance(snapshot.get("error"), dict)
                    and str(snapshot["error"].get("message") or "").startswith("E_OUTPUT_NOT_FOUND:")
                ):
                    snapshot["status"] = str(turn_run.get("status") or snapshot["status"])
                snapshot["updatedAt"] = int(turn_run.get("updatedAt") or snapshot["updatedAt"])
                snapshot["summary"] = str(turn_run.get("summary") or snapshot["summary"])
                steps = turn_run.get("steps")
                if isinstance(steps, list):
                    snapshot["steps"] = [dict(step) for step in steps if isinstance(step, dict)]
                if isinstance(turn_run.get("error"), dict):
                    snapshot["error"] = dict(turn_run.get("error"))
                warnings = turn_run.get("warnings")
                if isinstance(warnings, list) and warnings:
                    snapshot["warnings"] = [dict(w) for w in warnings if isinstance(w, dict)]
            return snapshot, record.session_payload

    def wait_for_job(
        self, session_id: str, job_id: str, timeout_sec: float
    ) -> tuple[dict[str, Any], dict[str, Any] | None, bool]:
        deadline = time.monotonic() + max(timeout_sec, 0.0)
        while True:
            snapshot, session_payload = self.get_job(session_id, job_id)
            if snapshot.get("status") in {"completed", "failed", "waiting_user"}:
                return snapshot, session_payload, True
            if time.monotonic() >= deadline:
                return snapshot, session_payload, False
            time.sleep(min(0.2, max(0.01, deadline - time.monotonic())))

    def _run_job(self, record: TurnJobRecord) -> None:
        with (record.lock or threading.Lock()):
            record.status = "running"
            record.updated_at = int(time.time() * 1000)
            record.summary = "已提交，等待 TS Agent 执行"
            record.steps = [{"id": "submit_turn", "title": "提交 TS Agent", "status": "running"}]
        try:
            result = submit_agent_turn(
                record.session_id,
                record.content,
                timeout_sec=None,
            )
            response = result.get("response", {}) if isinstance(result, dict) else {}
            diagnostic_failure = _extract_agent_diagnostic_failure(result)
            if diagnostic_failure is not None:
                raise diagnostic_failure
            output_file: Path | None = None
            if isinstance(response, dict):
                raw_path = response.get("outputDocxPath")
                if isinstance(raw_path, str) and raw_path.strip():
                    output_file = Path(raw_path.strip())
                    if not _is_readable_output_file(output_file):
                        raise RuntimeError(f"E_OUTPUT_NOT_FOUND: output path does not exist: {output_file}")
            session_payload = self._fetch_session(record.session_id)
            with (record.lock or threading.Lock()):
                record.session_payload = session_payload
                if output_file is not None:
                    record.output_path = str(output_file)
                if record.status not in {"completed", "failed", "waiting_user"}:
                    record.status = "completed"
                record.updated_at = int(time.time() * 1000)
                if record.steps:
                    record.steps[-1]["status"] = "completed"
                if not record.summary:
                    record.summary = "本轮处理已完成"
        except (TsAgentBridgeError, TsAgentBridgeTimeout) as exc:
            with (record.lock or threading.Lock()):
                record.status = "failed"
                record.updated_at = int(time.time() * 1000)
                record.summary = str(exc)
                record.error = {"message": str(exc)}
                if record.steps:
                    record.steps[-1]["status"] = "failed"
        except RuntimeDiagnosticFailure as exc:
            with (record.lock or threading.Lock()):
                record.status = "failed"
                record.updated_at = int(time.time() * 1000)
                record.summary = exc.message
                record.error = {"message": exc.message, "code": exc.code, "diagnostics": exc.diagnostics}
                if record.steps:
                    record.steps[-1]["status"] = "failed"
        except Exception as exc:  # noqa: BLE001
            with (record.lock or threading.Lock()):
                record.status = "failed"
                record.updated_at = int(time.time() * 1000)
                record.summary = str(exc)
                record.error = {"message": str(exc)}
                if record.steps:
                    record.steps[-1]["status"] = "failed"

    def _refresh_from_turn_run(self, record: TurnJobRecord) -> dict[str, Any] | None:
        if record.status in {"completed", "failed", "waiting_user"} and record.turn_run_id:
            return None
        try:
            result = get_turn_run_status(
                session_id=record.session_id,
                timeout_sec=self._status_timeout_sec,
            )
        except (TsAgentBridgeError, TsAgentBridgeTimeout):
            return None
        turn_run = result.get("turnRun") if isinstance(result, dict) else None
        if not isinstance(turn_run, dict):
            return None
        with (record.lock or threading.Lock()):
            if record.status == "failed" and isinstance(record.error, dict):
                message = str(record.error.get("message") or "")
                if message.startswith("E_OUTPUT_NOT_FOUND:"):
                    return None
            record.turn_run_id = str(turn_run.get("turnRunId") or "") or record.turn_run_id
            next_status = str(turn_run.get("status") or record.status)
            if record.status == "failed" and next_status == "completed":
                next_status = "failed"
            record.status = next_status
            record.updated_at = int(turn_run.get("updatedAt") or record.updated_at)
            record.summary = str(turn_run.get("summary") or record.summary)
            record.error = dict(turn_run.get("error")) if isinstance(turn_run.get("error"), dict) else record.error
            steps = turn_run.get("steps")
            if isinstance(steps, list):
                record.steps = [dict(step) for step in steps if isinstance(step, dict)]
        return turn_run


@dataclass
class TemplateJobRecord:
    job_id: str
    document_path: str
    template_path: str
    accepted_at: int
    updated_at: int
    status: str = "queued"
    summary: str = "已创建模板修改任务"
    steps: list[dict[str, Any]] | None = None
    error: dict[str, Any] | None = None
    output_path: str | None = None
    warnings: list[dict[str, Any]] | None = None
    debug: dict[str, Any] | None = None
    worker: threading.Thread | None = None
    lock: threading.Lock | None = None

    def snapshot(self) -> dict[str, Any]:
        payload = {
            "jobId": self.job_id,
            "sessionId": "templates",
            "status": self.status,
            "acceptedAt": self.accepted_at,
            "updatedAt": self.updated_at,
            "summary": self.summary,
            "steps": list(self.steps or []),
            "error": dict(self.error) if isinstance(self.error, dict) else None,
        }
        if self.output_path:
            payload["outputPath"] = self.output_path
        if self.warnings:
            payload["warnings"] = [dict(warning) for warning in self.warnings]
        if self.debug:
            payload["debug"] = json.loads(json.dumps(self.debug))
        return payload


class TemplateJobRegistry:
    def __init__(self, output_dir: Path) -> None:
        self._output_dir = output_dir
        self._jobs: dict[str, TemplateJobRecord] = {}
        self._lock = threading.Lock()

    def create_job(self, document_path: Path, template_path: Path) -> TemplateJobRecord:
        accepted_at = int(time.time() * 1000)
        config_warnings = collect_model_config_warnings(load_model_config())
        record = TemplateJobRecord(
            job_id=f"template-{uuid4().hex[:10]}",
            document_path=str(document_path),
            template_path=str(template_path),
            accepted_at=accepted_at,
            updated_at=accepted_at,
            warnings=config_warnings,
            steps=[
                {"id": "load_inputs", "title": "校验 DOCX 与 JSON 输入", "status": "queued"},
                {
                    "id": "run_template_pipeline",
                    "title": "执行固定模板编排",
                    "status": "queued",
                    **({"detail": _format_config_warnings(config_warnings)} if config_warnings else {}),
                },
                {"id": "validate_result", "title": "归一化模板执行结果", "status": "queued"},
                {"id": "materialize_output", "title": "确认输出 DOCX", "status": "queued"},
            ],
            lock=threading.Lock(),
        )
        with self._lock:
            self._jobs[record.job_id] = record
        return record

    def get_job(self, job_id: str) -> TemplateJobRecord:
        with self._lock:
            record = self._jobs.get(job_id)
        if record is None:
            raise KeyError(job_id)
        self._ensure_started(record)
        return record

    def start_job(self, job_id: str) -> None:
        with self._lock:
            record = self._jobs.get(job_id)
        if record is None:
            raise KeyError(job_id)
        self._ensure_started(record)

    def _ensure_started(self, record: TemplateJobRecord) -> None:
        with (record.lock or threading.Lock()):
            if record.worker is not None:
                return
            worker = threading.Thread(
                target=self._run_job,
                args=(record,),
                daemon=True,
                name=f"template-job-{record.job_id}",
            )
            record.worker = worker
        worker.start()

    def _run_job(self, record: TemplateJobRecord) -> None:
        try:
            self._mark_step(record, "load_inputs", "running", "正在验证输入文件")
            document_path = Path(record.document_path)
            template_path = Path(record.template_path)
            if not document_path.exists() or document_path.suffix.lower() != ".docx":
                raise FileNotFoundError(f"DOCX does not exist: {document_path}")
            if not template_path.exists() or template_path.suffix.lower() != ".json":
                raise FileNotFoundError(f"Template JSON does not exist: {template_path}")
            self._mark_step(record, "load_inputs", "completed")
            pipeline_detail = "正在调用 TS 模板 CLI"
            if record.warnings:
                pipeline_detail = f"{pipeline_detail}\n{_format_config_warnings(record.warnings)}"
            self._mark_step(record, "run_template_pipeline", "running", pipeline_detail)
            report = run_template_job(str(document_path), str(template_path))
            runtime_warnings = _normalize_template_run_warnings(report.get("warnings"))
            if runtime_warnings:
                with (record.lock or threading.Lock()):
                    record.warnings = [*list(record.warnings or []), *runtime_warnings]
            self._mark_step(
                record,
                "run_template_pipeline",
                "completed",
                _format_stage_timings(report.get("stage_timings_ms")),
            )

            self._mark_step(record, "validate_result", "running", "正在归一化执行报告")
            status = str(report.get("status") or "").strip()
            runtime_outcome = report.get("runtimeOutcome") if isinstance(report.get("runtimeOutcome"), dict) else {}
            runtime_status = str(runtime_outcome.get("status") or "").strip()
            if runtime_status in {"failed", "skipped"}:
                status = "failed"
            execution_result = report.get("execution_result") if isinstance(report.get("execution_result"), dict) else {}
            validation_result = report.get("validation_result") if isinstance(report.get("validation_result"), dict) else {}
            issues = self._collect_report_issues(validation_result, execution_result)
            first_issue = issues[0] if issues else None
            refinement_summary = _extract_template_refinement_summary(report, first_issue)

            if status == "executed" and bool(execution_result.get("applied")):
                self._mark_step(record, "validate_result", "completed")
                self._mark_step(record, "materialize_output", "running", "正在确认输出文件")
                output_path = str(execution_result.get("output_docx_path") or "").strip()
                if not output_path:
                    raise RuntimeError("E_TEMPLATE_OUTPUT_NOT_FOUND: template run did not provide output_docx_path.")
                output_file = Path(output_path)
                if not _is_readable_output_file(output_file):
                    raise FileNotFoundError(f"E_TEMPLATE_OUTPUT_NOT_FOUND: output DOCX does not exist: {output_file}")
                with (record.lock or threading.Lock()):
                    record.output_path = str(output_file)
                self._mark_step(record, "materialize_output", "completed")
                with (record.lock or threading.Lock()):
                    record.status = "completed" if record.output_path else "failed"
                    record.updated_at = int(time.time() * 1000)
                    record.summary = str(
                        execution_result.get("change_summary") or "模板修改任务已完成"
                    )
                    record.error = None
                return

            failure_message = str(runtime_outcome.get("summary") or "").strip() or self._resolve_failure_message(first_issue)
            self._mark_step(
                record,
                "validate_result",
                "failed",
                _format_issue_detail_with_refinement_summary(first_issue, refinement_summary),
            )
            with (record.lock or threading.Lock()):
                record.status = "failed"
                record.updated_at = int(time.time() * 1000)
                record.summary = failure_message
                record.error = {"message": failure_message}
                record.debug = (
                    {"refinementSummary": refinement_summary}
                    if refinement_summary
                    else None
                )
        except (TemplateBridgeError, TemplateBridgeTimeout) as exc:
            self._fail_running_step(record, str(exc), bridge_error=exc)
        except Exception as exc:  # noqa: BLE001
            self._fail_running_step(record, str(exc))

    def _mark_step(
        self,
        record: TemplateJobRecord,
        step_id: str,
        status: str,
        detail: str | None = None,
    ) -> None:
        with (record.lock or threading.Lock()):
            record.updated_at = int(time.time() * 1000)
            if record.steps is None:
                record.steps = []
            for step in record.steps:
                if step.get("id") != step_id:
                    continue
                step["status"] = status
                if detail is None:
                    step.pop("detail", None)
                else:
                    step["detail"] = detail
                return
            next_step: dict[str, Any] = {"id": step_id, "title": step_id, "status": status}
            if detail is not None:
                next_step["detail"] = detail
            record.steps.append(next_step)

    def _fail_running_step(
        self,
        record: TemplateJobRecord,
        message: str,
        *,
        bridge_error: Exception | None = None,
    ) -> None:
        with (record.lock or threading.Lock()):
            record.status = "failed"
            record.updated_at = int(time.time() * 1000)
            record.summary = message
            record.error = _template_bridge_error_payload(message, bridge_error)
            if record.steps:
                detail = _format_template_bridge_step_detail(message, bridge_error)
                for step in reversed(record.steps):
                    if step.get("status") == "running":
                        step["status"] = "failed"
                        step["detail"] = detail
                        break
                else:
                    record.steps[-1]["status"] = "failed"
                    record.steps[-1]["detail"] = detail

    def _collect_report_issues(
        self,
        validation_result: dict[str, Any],
        execution_result: dict[str, Any],
    ) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        for source in (validation_result.get("issues"), execution_result.get("issues")):
            if isinstance(source, list):
                for issue in source:
                    if isinstance(issue, dict):
                        issues.append(issue)
        return issues

    def _format_issue_detail(self, issue: dict[str, Any] | None) -> str:
        return _format_template_issue_detail(issue)

    def _resolve_failure_message(self, issue: dict[str, Any] | None) -> str:
        if isinstance(issue, dict):
            message = str(issue.get("message") or "").strip()
            if message:
                return message
        return "模板修改任务失败"


@dataclass
class FormattingJobRecord:
    job_id: str
    request_payload: dict[str, Any]
    document: dict[str, Any]
    accepted_at: int
    updated_at: int
    status: str = "queued"
    summary: str = "已创建格式修改任务"
    steps: list[dict[str, Any]] | None = None
    error: dict[str, Any] | None = None
    warnings: list[dict[str, Any]] | None = None
    output_path: str | None = None
    worker: threading.Thread | None = None
    lock: threading.Lock | None = None

    def snapshot(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "jobId": self.job_id,
            "status": self.status,
            "acceptedAt": self.accepted_at,
            "updatedAt": self.updated_at,
            "summary": self.summary,
            "steps": list(self.steps or []),
            "error": dict(self.error) if isinstance(self.error, dict) else None,
            "document": json.loads(json.dumps(self.document)),
        }
        if self.warnings:
            payload["warnings"] = [dict(warning) for warning in self.warnings]
        if self.output_path:
            payload["outputPath"] = self.output_path
            payload["downloadUrl"] = f"/api/workspace/format-runs/{self.job_id}/download"
        return payload

    def summary_snapshot(self) -> dict[str, Any]:
        payload = {
            "jobId": self.job_id,
            "fileName": str(self.document.get("fileName") or "未命名文档"),
            "status": self.status,
            "createdAt": self.accepted_at,
            "updatedAt": self.updated_at,
            "summary": self.summary,
        }
        if self.output_path:
            payload["outputPath"] = self.output_path
            payload["downloadUrl"] = f"/api/workspace/format-runs/{self.job_id}/download"
        return payload


class FormattingJobRegistry:
    def __init__(self, sync_timeout_sec: float) -> None:
        self._sync_timeout_sec = sync_timeout_sec
        self._jobs: dict[str, FormattingJobRecord] = {}
        self._lock = threading.Lock()

    def create_job(self, request_payload: dict[str, Any], document: dict[str, Any]) -> FormattingJobRecord:
        accepted_at = int(time.time() * 1000)
        record = FormattingJobRecord(
            job_id=f"format-{uuid4().hex[:10]}",
            request_payload=json.loads(json.dumps(request_payload)),
            document=json.loads(json.dumps(document)),
            accepted_at=accepted_at,
            updated_at=accepted_at,
            warnings=collect_model_config_warnings(load_model_config()),
            steps=[
                {"id": "validate_request", "title": "校验请求与文档", "status": "queued"},
                {"id": "assemble_prompt", "title": "组装结构化格式指令", "status": "queued"},
                {"id": "run_agent", "title": "执行格式修改 Agent", "status": "queued"},
                {"id": "validate_output", "title": "校验输出 DOCX", "status": "queued"},
                {"id": "finalize", "title": "完成任务并生成下载入口", "status": "queued"},
            ],
            lock=threading.Lock(),
        )
        worker = threading.Thread(
            target=self._run_job,
            args=(record,),
            daemon=True,
            name=f"format-job-{record.job_id}",
        )
        record.worker = worker
        with self._lock:
            self._jobs[record.job_id] = record
        worker.start()
        return record

    def get_job(self, job_id: str) -> FormattingJobRecord:
        with self._lock:
            record = self._jobs.get(job_id)
        if record is None:
            raise KeyError(job_id)
        return record

    def list_history(self) -> list[dict[str, Any]]:
        with self._lock:
            records = list(self._jobs.values())
        return [record.summary_snapshot() for record in sorted(records, key=lambda item: item.accepted_at, reverse=True)]

    def _run_job(self, record: FormattingJobRecord) -> None:
        try:
            self._mark_step(record, "validate_request", "running", "正在校验上传文档与格式配置")
            document_path = Path(str(record.document.get("uploadedPath") or ""))
            if not document_path.exists() or document_path.suffix.lower() != ".docx":
                raise FileNotFoundError(f"DOCX does not exist: {document_path}")
            if not isinstance(record.request_payload.get("config"), dict):
                raise ValueError("config is required.")
            self._mark_step(record, "validate_request", "completed")

            self._mark_step(record, "assemble_prompt", "running", "正在将表单配置转换为 Agent 指令")
            prompt = _assemble_formatting_prompt(record.document, record.request_payload)
            self._mark_step(record, "assemble_prompt", "completed")

            self._mark_step(record, "run_agent", "running", "正在调用后端 Agent")
            result = run_langgraph_format(str(document_path), prompt, timeout_sec=None)
            diagnostic_failure = _extract_agent_diagnostic_failure(result)
            if diagnostic_failure is not None:
                raise diagnostic_failure
            output_path = _extract_agent_output_path(result)
            if not output_path:
                raise FormatOutputFailure("E_OUTPUT_NOT_FOUND: output path does not exist: <missing>")
            self._mark_step(record, "run_agent", "completed")

            self._mark_step(record, "validate_output", "running", "正在确认输出文件可下载")
            output_file = Path(output_path)
            if not _is_readable_output_file(output_file):
                raise FormatOutputFailure(
                    f"E_OUTPUT_NOT_FOUND: output path does not exist: {output_file}",
                    str(output_file),
                )
            self._mark_step(record, "validate_output", "completed")

            self._mark_step(record, "finalize", "running", "正在生成下载入口")
            with (record.lock or threading.Lock()):
                record.output_path = str(output_file)
                record.status = "completed"
                record.updated_at = int(time.time() * 1000)
                record.summary = _extract_agent_summary(result) or "格式修改任务已完成"
            self._mark_step(record, "finalize", "completed")
        except (
            TsAgentBridgeError,
            TsAgentBridgeTimeout,
            LangGraphFormatBridgeError,
            LangGraphFormatBridgeTimeout,
        ) as exc:
            error_code = str(getattr(exc, "code", "") or "E_AGENT_BRIDGE_FAILED")
            error_payload: dict[str, Any] = {"message": str(exc), "code": error_code}
            diagnostics = getattr(exc, "diagnostics", None)
            if isinstance(diagnostics, list):
                error_payload["diagnostics"] = _dedupe_agent_diagnostics(diagnostics)
            self._fail_running_step(record, str(exc), error_payload)
        except RuntimeDiagnosticFailure as exc:
            self._fail_running_step(
                record,
                exc.message,
                {"message": exc.message, "code": exc.code, "diagnostics": exc.diagnostics},
            )
        except FormatOutputFailure as exc:
            self._fail_running_step(record, exc.message, exc.to_error_payload())
        except Exception as exc:  # noqa: BLE001
            self._fail_running_step(record, str(exc), {"message": str(exc)})

    def _mark_step(
        self,
        record: FormattingJobRecord,
        step_id: str,
        status: str,
        detail: str | None = None,
    ) -> None:
        with (record.lock or threading.Lock()):
            record.updated_at = int(time.time() * 1000)
            if status in {"running", "queued"} and record.status not in {"failed", "completed", "waiting_user"}:
                record.status = "running" if status == "running" else record.status
            for step in record.steps or []:
                if step.get("id") != step_id:
                    continue
                step["status"] = status
                if detail is None:
                    step.pop("detail", None)
                else:
                    step["detail"] = detail
                return

    def _fail_running_step(self, record: FormattingJobRecord, summary: str, error: dict[str, Any]) -> None:
        with (record.lock or threading.Lock()):
            record.status = "failed"
            record.updated_at = int(time.time() * 1000)
            record.summary = summary
            record.error = error
            for step in reversed(record.steps or []):
                if step.get("status") == "running":
                    step["status"] = "failed"
                    step["detail"] = summary
                    break
            else:
                if record.steps:
                    record.steps[-1]["status"] = "failed"
                    record.steps[-1]["detail"] = summary


def _is_readable_output_file(output_file: Path) -> bool:
    return output_file.exists() and output_file.is_file() and output_file.stat().st_size > 0


def _build_workspace_document(upload_path: Path, file_name: str, *, size_bytes: int) -> dict[str, Any]:
    return {
        "documentId": f"doc-{uuid4().hex[:10]}",
        "fileName": file_name,
        "uploadedPath": str(upload_path),
        "sizeBytes": size_bytes,
        "uploadedAt": int(time.time() * 1000),
        "analysis": {
            "health": {
                "status": "unknown",
                "summary": "已上传，等待格式分析",
                "issues": [],
            },
            "outline": [],
            "metadata": {},
        },
    }


def _config_value(mode: str, value: Any | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"mode": mode}
    if value is not None:
        payload["value"] = value
    return payload


def _default_heading_config(level: int) -> dict[str, Any]:
    return {
        "fontFamily": _config_value("default", "黑体" if level <= 2 else "宋体"),
        "fontSizePt": _config_value("default", 22 - (level * 2) if level <= 4 else 12),
        "bold": _config_value("default", True),
        "numbering": _config_value("no_change"),
        "paragraphBeforePt": _config_value("default", 12),
        "paragraphAfterPt": _config_value("default", 6),
    }


def _default_formatting_config() -> dict[str, Any]:
    return {
        "globalTypography": {
            "fontFamily": _config_value("default", "宋体"),
            "fontSizePt": _config_value("default", 12),
            "lineSpacing": _config_value("default", 1.5),
            "paragraphBeforePt": _config_value("default", 0),
            "paragraphAfterPt": _config_value("default", 0),
        },
        "headings": {f"h{level}": _default_heading_config(level) for level in range(1, 7)},
    }


def _no_change_formatting_config() -> dict[str, Any]:
    def no_change_group(keys: list[str]) -> dict[str, Any]:
        return {key: _config_value("no_change") for key in keys}

    return {
        "globalTypography": no_change_group([
            "fontFamily",
            "fontSizePt",
            "lineSpacing",
            "paragraphBeforePt",
            "paragraphAfterPt",
        ]),
        "headings": {
            f"h{level}": no_change_group([
                "fontFamily",
                "fontSizePt",
                "bold",
                "numbering",
                "paragraphBeforePt",
                "paragraphAfterPt",
            ])
            for level in range(1, 7)
        },
    }


def _list_template_meta(templates_dir: Path) -> list[dict[str, Any]]:
    templates: list[dict[str, Any]] = []
    if not templates_dir.exists():
        return templates
    for path in sorted(templates_dir.glob("*.json"), key=lambda item: item.name.lower()):
        if not path.is_file():
            continue
        templates.append(_read_template_meta(path))
    return templates


def _read_template_meta(path: Path) -> dict[str, Any]:
    fallback_id = path.stem
    meta: dict[str, Any] = {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        candidate = parsed.get("template_meta") if isinstance(parsed, dict) else None
        if isinstance(candidate, dict):
            meta = candidate
    except Exception:
        meta = {}
    tags = meta.get("tags")
    return {
        "id": str(meta.get("id") or fallback_id),
        "name": str(meta.get("name") or fallback_id),
        "version": str(meta.get("version") or "unknown"),
        **({"description": str(meta.get("description"))} if meta.get("description") else {}),
        "tags": [str(tag) for tag in tags] if isinstance(tags, list) else [],
        "path": str(path),
    }


def _assemble_formatting_prompt(document: dict[str, Any], request_payload: dict[str, Any]) -> str:
    payload = {
        "task": "format_document_with_workspace_config",
        "document": {
            "documentId": document.get("documentId"),
            "fileName": document.get("fileName"),
            "uploadedPath": document.get("uploadedPath"),
        },
        "config": request_payload.get("config"),
        "templateId": request_payload.get("templateId"),
        "commandText": str(request_payload.get("commandText") or "").strip(),
        "customRequirement": str(request_payload.get("customRequirement") or "").strip(),
    }
    return (
        "请根据以下结构化 Workspace 请求修改已上传 DOCX 的格式。"
        "字段 mode=default 表示应用系统推荐值，mode=custom 表示应用 value，mode=no_change 表示不要修改该字段。\n"
        f"```json\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n```"
    )


def _extract_agent_output_path(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    response = result.get("response") if isinstance(result.get("response"), dict) else {}
    outcome = response.get("runtimeOutcome") if isinstance(response.get("runtimeOutcome"), dict) else {}
    artifact = outcome.get("artifact") if isinstance(outcome.get("artifact"), dict) else {}
    for key in ("outputDocxPath", "outputPath"):
        value = response.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    artifact_path = artifact.get("path")
    if isinstance(artifact_path, str) and artifact_path.strip():
        return artifact_path.strip()
    value = result.get("outputDocxPath") or result.get("outputPath")
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _extract_agent_diagnostic_failure(result: Any) -> RuntimeDiagnosticFailure | None:
    diagnostics = _extract_agent_diagnostics(result)
    outcome = _extract_runtime_outcome(result)
    outcome_status = outcome.get("status") if outcome else None
    if outcome_status in {"failed", "skipped"}:
        code = next(
            (
                str(diagnostic.get("error_code") or "").strip()
                for diagnostic in diagnostics
                if str(diagnostic.get("error_code") or "").strip()
            ),
            "E_RUNTIME_OUTCOME_SKIPPED" if outcome_status == "skipped" else "E_RUNTIME_OUTCOME_FAILED",
        )
        summary = str(outcome.get("summary") or "").strip()
        if diagnostics:
            request_id = str(diagnostics[0].get("request_id") or "").strip()
            if request_id and request_id not in summary:
                summary = f"{summary} (request_id={request_id})" if summary else request_id
        message = summary or code
        return RuntimeDiagnosticFailure(code, message, diagnostics)
    if not diagnostics:
        return None
    has_changed_mutation = any(
        diagnostic.get("stage") == "write_tool" and diagnostic.get("mutation_changed") is True
        for diagnostic in diagnostics
    )
    for diagnostic in diagnostics:
        stage = str(diagnostic.get("stage") or "").strip()
        code = str(diagnostic.get("error_code") or "").strip()
        if stage == "write_tool" and code and code != "E_PATCH_NO_EFFECT":
            request_id = str(diagnostic.get("request_id") or "").strip()
            message = str(diagnostic.get("message") or code).strip()
            detail = f"{code}: {message}" if code not in message else message
            if request_id:
                detail = f"{detail} (request_id={request_id})"
            return RuntimeDiagnosticFailure(code, detail, diagnostics)
        if code == "E_PATCH_NO_EFFECT" and has_changed_mutation:
            continue
        if code == "E_PATCH_NO_EFFECT" or (stage in {"reconcile", "materialize", "materialize_validation"} and code):
            request_id = str(diagnostic.get("request_id") or "").strip()
            message = str(diagnostic.get("message") or code).strip()
            detail = f"{code}: {message}" if code not in message else message
            if request_id:
                detail = f"{detail} (request_id={request_id})"
            return RuntimeDiagnosticFailure(code, detail, diagnostics)
    return None


def _extract_runtime_outcome(result: Any) -> dict[str, Any] | None:
    if not isinstance(result, dict):
        return None
    response = result.get("response") if isinstance(result.get("response"), dict) else {}
    outcome = response.get("runtimeOutcome")
    return dict(outcome) if isinstance(outcome, dict) else None


def _extract_agent_diagnostics(result: Any) -> list[dict[str, Any]]:
    if not isinstance(result, dict):
        return []
    candidates: list[Any] = []
    response = result.get("response") if isinstance(result.get("response"), dict) else {}
    candidates.extend(
        [
            response.get("runtimeOutcome", {}).get("diagnostics")
            if isinstance(response.get("runtimeOutcome"), dict)
            else None,
            response.get("diagnostics"),
            response.get("runtimeDiagnostics"),
            result.get("diagnostics"),
            result.get("runtimeDiagnostics"),
        ]
    )
    state = response.get("state") if isinstance(response.get("state"), dict) else result.get("state")
    if isinstance(state, dict):
        candidates.append(state.get("diagnostics"))
    diagnostics: list[dict[str, Any]] = []
    for candidate in candidates:
        if isinstance(candidate, list):
            diagnostics.extend([dict(item) for item in candidate if isinstance(item, dict)])
    return _dedupe_agent_diagnostics(diagnostics)


def _dedupe_agent_diagnostics(diagnostics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    for diagnostic in diagnostics:
        key = _agent_diagnostic_dedupe_key(diagnostic)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(dict(diagnostic))
    return deduped


def _agent_diagnostic_dedupe_key(diagnostic: dict[str, Any]) -> tuple[str, str, str, str, str, str, str, str]:
    output_path = diagnostic.get("output_path")
    if output_path is None:
        output_path = diagnostic.get("outputPath")
    details = diagnostic.get("details")
    try:
        details_key = json.dumps(details, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        details_key = repr(details)
    return (
        str(diagnostic.get("stage") or "").strip(),
        str(diagnostic.get("diagnostic_kind") or "").strip(),
        str(diagnostic.get("validation_stage") or "").strip(),
        str(diagnostic.get("request_id") or "").strip(),
        str(diagnostic.get("error_code") or "").strip(),
        str(diagnostic.get("message") or "").strip(),
        str(output_path or "").strip(),
        details_key,
    )


def _extract_agent_summary(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    response = result.get("response") if isinstance(result.get("response"), dict) else {}
    outcome = response.get("runtimeOutcome") if isinstance(response.get("runtimeOutcome"), dict) else {}
    value = outcome.get("summary")
    if isinstance(value, str) and value.strip():
        return value.strip()
    for key in ("summary", "changeSummary", "message"):
        value = response.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    value = result.get("summary")
    return value.strip() if isinstance(value, str) and value.strip() else ""


class WebApiServer:
    def __init__(self, config: WebApiConfig | None = None) -> None:
        self.config = config or WebApiConfig()
        self.config.front_dist_dir.mkdir(parents=True, exist_ok=True)
        self.config.upload_dir.mkdir(parents=True, exist_ok=True)
        self.config.templates_dir.mkdir(parents=True, exist_ok=True)
        self.config.output_dir.mkdir(parents=True, exist_ok=True)
        self._sync_request_timeout_sec = _resolve_sync_request_timeout_sec(
            self.config.sync_request_timeout_sec
        )
        self._turn_jobs = TurnJobRegistry(
            self._sync_request_timeout_sec, self._fetch_normalized_session_sync
        )
        self._template_jobs = TemplateJobRegistry(self.config.output_dir)
        self._formatting_jobs = FormattingJobRegistry(self._sync_request_timeout_sec)
        self._workspace_documents: dict[str, dict[str, Any]] = {}
        self._workspace_documents_lock = threading.Lock()

        handler_cls = self._build_handler()
        self._httpd = ThreadingHTTPServer((self.config.host, self.config.port), handler_cls)
        self._thread: threading.Thread | None = None

    @property
    def server_address(self) -> tuple[str, int]:
        host, port = self._httpd.server_address[:2]
        return str(host), int(port)

    @property
    def base_url(self) -> str:
        host, port = self.server_address
        return f"http://{host}:{port}"

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _fetch_normalized_session_sync(self, session_id: str) -> dict[str, Any]:
        state = get_session_state(session_id, timeout_sec=self._sync_request_timeout_sec)
        session = state.get("session") if isinstance(state, dict) else None
        if not isinstance(session, dict):
            return {
                "sessionId": session_id,
                "title": session_id,
                "messages": [],
                "attachedDocument": None,
            }
        turns = session.get("turns", [])
        messages: list[dict[str, Any]] = []
        if isinstance(turns, list):
            for index, turn in enumerate(turns):
                if not isinstance(turn, dict):
                    continue
                role = str(turn.get("role", "")).strip()
                content = str(turn.get("content", "")).strip()
                if not role:
                    continue
                message: dict[str, Any] = {
                        "messageId": f"{session_id}-{index}",
                        "sessionId": session_id,
                        "role": role,
                        "content": content,
                    }
                client_created_at = turn.get("clientCreatedAt")
                if client_created_at is not None:
                    message["clientCreatedAt"] = client_created_at
                attachments = turn.get("attachments")
                if isinstance(attachments, list) and attachments:
                    message["attachments"] = attachments
                messages.append(message)
        attached = session.get("attachedDocument")
        return {
            "sessionId": str(session.get("sessionId") or session_id),
            "title": str(session.get("title") or session.get("sessionId") or session_id),
            "messages": messages,
            "attachedDocument": dict(attached) if isinstance(attached, dict) else None,
        }

    def _build_handler(self) -> type[BaseHTTPRequestHandler]:
        config = self.config

        class RequestHandler(BaseHTTPRequestHandler):
            server_version = "DocumentFormatCorrectionWebApi/1.0"

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path
                if path == "/api/health":
                    config_data = load_model_config()
                    warnings = collect_model_config_warnings(config_data)
                    is_placeholder = (
                        config_data.chat.api_key in ("sk-...", "sk-your-api-key-here", "")
                        or config_data.chat.model in ("model_name", "")
                    )
                    self._send_json({
                        "ok": True,
                        "baseUrl": server.base_url,
                        "configReady": not is_placeholder and not warnings,
                        "warnings": warnings,
                    })
                    return
                if path.startswith("/api/runtime-events/"):
                    self._handle_runtime_events(path, parsed.query)
                    return
                if path == "/api/workspace/default-config":
                    self._handle_workspace_default_config()
                    return
                if path == "/api/workspace/history":
                    self._handle_workspace_history()
                    return
                if path.startswith("/api/workspace/format-runs/") and path.endswith("/download"):
                    self._handle_download_formatting_run(path)
                    return
                if path.startswith("/api/workspace/format-runs/"):
                    self._handle_get_formatting_run(path)
                    return
                if path == "/api/templates/configs":
                    self._handle_template_configs()
                    return
                if path.startswith("/api/templates/runs/"):
                    self._handle_get_template_run(path)
                    return
                if path == "/api/sessions":
                    self._handle_list_sessions()
                    return
                if path.startswith("/api/sessions/") and "/message-jobs/" in path:
                    self._handle_get_message_job(path)
                    return
                if path.startswith("/api/sessions/"):
                    self._handle_get_session(path)
                    return
                if path == "/api/model-config":
                    self._handle_get_model_config()
                    return
                self._serve_front_asset(path)

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path
                if path == "/api/workspace/documents":
                    self._handle_workspace_upload_document()
                    return
                if path == "/api/workspace/format-runs":
                    self._handle_create_formatting_run()
                    return
                if path == "/api/templates/import-document":
                    self._handle_template_import_document()
                    return
                if path == "/api/templates/runs":
                    self._handle_create_template_run()
                    return
                if path == "/api/templates/open-output":
                    self._handle_open_template_output()
                    return
                if path == "/api/sessions":
                    self._handle_create_session()
                    return
                if path.startswith("/api/sessions/") and path.endswith("/messages/async"):
                    self._handle_submit_turn_async(path)
                    return
                if path.startswith("/api/sessions/") and path.endswith("/messages"):
                    self._handle_submit_turn(path)
                    return
                if path.startswith("/api/sessions/") and path.endswith("/attach-document"):
                    self._handle_attach_document(path)
                    return
                self._send_json_error(HTTPStatus.NOT_FOUND, "API route not found.")

            def do_PATCH(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path
                if path.startswith("/api/sessions/"):
                    self._handle_update_session(path)
                    return
                self._send_json_error(HTTPStatus.NOT_FOUND, "API route not found.")

            def do_PUT(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                if parsed.path == "/api/model-config":
                    self._handle_save_model_config()
                    return
                self._send_json_error(HTTPStatus.NOT_FOUND, "API route not found.")

            def do_DELETE(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path
                if path.startswith("/api/sessions/"):
                    self._handle_delete_session(path)
                    return
                self._send_json_error(HTTPStatus.NOT_FOUND, "API route not found.")

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
                return

            def _handle_workspace_upload_document(self) -> None:
                content_type = self.headers.get("Content-Type", "")
                if _get_content_type(content_type) != "multipart/form-data":
                    self._send_json_error(
                        HTTPStatus.BAD_REQUEST,
                        "Content-Type must be multipart/form-data.",
                    )
                    return

                raw_body = self._read_raw_body()
                try:
                    uploaded_file = _parse_uploaded_file(content_type, raw_body)
                except ValueError as exc:
                    self._send_json_error(HTTPStatus.BAD_REQUEST, str(exc))
                    return

                original_name = Path(uploaded_file["filename"]).name or "upload.docx"
                if not original_name.lower().endswith(".docx"):
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "Only .docx files are supported.")
                    return

                upload_path = config.upload_dir / f"{uuid4().hex}-{original_name}"
                content = uploaded_file["content"]
                with upload_path.open("wb") as fh:
                    fh.write(content)

                document = _build_workspace_document(
                    upload_path,
                    original_name,
                    size_bytes=len(content) if isinstance(content, bytes) else upload_path.stat().st_size,
                )
                with server._workspace_documents_lock:
                    server._workspace_documents[document["documentId"]] = document
                self._send_json({"document": document})

            def _handle_workspace_default_config(self) -> None:
                self._send_json(
                    {
                        "config": _default_formatting_config(),
                        "templates": _list_template_meta(config.templates_dir),
                    }
                )

            def _handle_create_formatting_run(self) -> None:
                body = self._read_json_body()
                if body is None:
                    return
                document_id = str(body.get("documentId") or "").strip()
                if not document_id:
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "documentId is required.")
                    return
                if not isinstance(body.get("config"), dict):
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "config is required.")
                    return
                with server._workspace_documents_lock:
                    document = server._workspace_documents.get(document_id)
                if document is None:
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Workspace document not found.")
                    return
                job = server._formatting_jobs.create_job(body, document)
                self._send_json({"job": job.snapshot()}, status=HTTPStatus.ACCEPTED)

            def _handle_get_formatting_run(self, path: str) -> None:
                job_id = self._extract_formatting_job_id(path)
                if not job_id:
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Formatting job route not found.")
                    return
                try:
                    job = server._formatting_jobs.get_job(job_id)
                except KeyError:
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Formatting job not found.")
                    return
                self._send_json({"job": job.snapshot()})

            def _handle_workspace_history(self) -> None:
                self._send_json({"runs": server._formatting_jobs.list_history()})

            def _handle_download_formatting_run(self, path: str) -> None:
                job_id = self._extract_formatting_download_job_id(path)
                if not job_id:
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Formatting download route not found.")
                    return
                try:
                    job = server._formatting_jobs.get_job(job_id)
                except KeyError:
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Formatting job not found.")
                    return
                snapshot = job.snapshot()
                if snapshot.get("status") != "completed":
                    self._send_json_error(
                        HTTPStatus.CONFLICT,
                        "Formatting job is not completed.",
                        {"code": "E_FORMATTING_JOB_NOT_COMPLETED", "jobId": job_id, "status": snapshot.get("status")},
                    )
                    return
                output_path = str(snapshot.get("outputPath") or "").strip()
                output_file = Path(output_path)
                if not output_path or not _is_readable_output_file(output_file):
                    self._send_json_error(
                        HTTPStatus.CONFLICT,
                        "Output path does not exist.",
                        {"code": "E_OUTPUT_NOT_FOUND", "jobId": job_id, "outputPath": output_path},
                    )
                    return
                self._send_docx_file(output_file)

            def _handle_template_configs(self) -> None:
                self._send_json({"templates": _list_template_meta(config.templates_dir)})

            def _handle_template_import_document(self) -> None:
                content_type = self.headers.get("Content-Type", "")
                if _get_content_type(content_type) != "multipart/form-data":
                    self._send_json_error(
                        HTTPStatus.BAD_REQUEST,
                        "Content-Type must be multipart/form-data.",
                    )
                    return

                raw_body = self._read_raw_body()
                try:
                    uploaded_file = _parse_uploaded_file(content_type, raw_body)
                except ValueError as exc:
                    self._send_json_error(HTTPStatus.BAD_REQUEST, str(exc))
                    return

                original_name = Path(uploaded_file["filename"]).name or "upload.docx"
                if not original_name.lower().endswith(".docx"):
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "Only .docx files are supported.")
                    return

                upload_path = config.upload_dir / f"{uuid4().hex}-{original_name}"
                with upload_path.open("wb") as fh:
                    fh.write(uploaded_file["content"])

                self._send_json(
                    {
                        "document": {
                            "fileName": original_name,
                            "uploadedPath": str(upload_path),
                        }
                    }
                )

            def _handle_create_template_run(self) -> None:
                body = self._read_json_body()
                if body is None:
                    return

                document_path_raw = str(body.get("documentPath") or "").strip()
                template_path_raw = str(body.get("templatePath") or "").strip()
                if not document_path_raw or not template_path_raw:
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "documentPath and templatePath are required.")
                    return
                document_path = Path(document_path_raw)
                template_path = Path(template_path_raw)
                if not document_path.exists() or document_path.suffix.lower() != ".docx":
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "documentPath must point to an existing .docx file.")
                    return
                if not template_path.exists() or template_path.suffix.lower() != ".json":
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "templatePath must point to an existing .json file.")
                    return

                job = server._template_jobs.create_job(document_path, template_path)
                snapshot = job.snapshot()
                server._template_jobs.start_job(job.job_id)
                self._send_json({"job": snapshot}, status=HTTPStatus.ACCEPTED)

            def _handle_get_template_run(self, path: str) -> None:
                job_id = self._extract_template_job_id(path)
                if not job_id:
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Template job route not found.")
                    return
                try:
                    job = server._template_jobs.get_job(job_id)
                except KeyError:
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Template job not found.")
                    return
                snapshot = job.snapshot()
                payload: dict[str, Any] = {"job": snapshot}
                if job.output_path:
                    payload["outputPath"] = job.output_path
                self._send_json(payload)

            def _handle_open_template_output(self) -> None:
                body = self._read_json_body()
                if body is None:
                    return

                output_path_raw = str(body.get("outputPath") or "").strip()
                if not output_path_raw:
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "outputPath is required.")
                    return
                output_path = Path(output_path_raw)
                if not output_path.exists():
                    self._send_json_error(
                        HTTPStatus.CONFLICT,
                        "Output path does not exist.",
                        {"code": "E_OUTPUT_NOT_FOUND", "outputPath": str(output_path)},
                    )
                    return

                try:
                    _open_file_manager(output_path.parent)
                except OSError as exc:
                    self._send_json_error(
                        HTTPStatus.BAD_GATEWAY,
                        str(exc),
                        {"code": "E_OPEN_OUTPUT_FAILED", "outputPath": str(output_path)},
                    )
                    return
                self._send_json({"ok": True})

            def _handle_list_sessions(self) -> None:
                try:
                    result = list_sessions(timeout_sec=server._sync_request_timeout_sec)
                    sessions = result.get("sessions", [])
                    payload = []
                    for session in sessions:
                        if not isinstance(session, dict):
                            continue
                        session_id = str(session.get("sessionId", "")).strip()
                        if not session_id:
                            continue
                        payload.append(
                            {
                                "sessionId": session_id,
                                "title": str(session.get("title") or session_id),
                                "createdAt": int(session.get("createdAt") or 0),
                                "updatedAt": int(session.get("updatedAt") or 0),
                            }
                        )
                    self._send_json({"sessions": payload})
                except (TsAgentBridgeError, TsAgentBridgeTimeout) as exc:
                    self._send_bridge_error(exc)

            def _handle_runtime_events(self, path: str, query: str) -> None:
                run_id = unquote(path[len("/api/runtime-events/"):]).strip()
                if not run_id or "/" in run_id:
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "runId is required.")
                    return
                values = parse_qs(query)
                after_seq: int | None = None
                if values.get("afterSeq"):
                    try:
                        after_seq = int(values["afterSeq"][0])
                    except ValueError:
                        self._send_json_error(HTTPStatus.BAD_REQUEST, "afterSeq must be an integer.")
                        return
                try:
                    result = replay_runtime_events(run_id, after_seq=after_seq, timeout_sec=server._sync_request_timeout_sec)
                    self._send_json(result)
                except (TsAgentBridgeError, TsAgentBridgeTimeout) as exc:
                    self._send_bridge_error(exc)

            def _handle_create_session(self) -> None:
                body = self._read_json_body()
                session_id = str((body or {}).get("sessionId") or "").strip() or f"chat-{uuid4().hex[:8]}"
                try:
                    create_session(session_id, timeout_sec=server._sync_request_timeout_sec)
                    session_payload = self._fetch_normalized_session(session_id)
                    self._send_json({"session": session_payload}, status=HTTPStatus.CREATED)
                except (TsAgentBridgeError, TsAgentBridgeTimeout) as exc:
                    self._send_bridge_error(exc)

            def _handle_get_session(self, path: str) -> None:
                session_id, suffix = self._extract_session_path(path)
                if not session_id or suffix:
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Session route not found.")
                    return
                try:
                    session_payload = self._fetch_normalized_session(session_id)
                    self._send_json({"session": session_payload})
                except (TsAgentBridgeError, TsAgentBridgeTimeout) as exc:
                    self._send_bridge_error(exc)

            def _handle_update_session(self, path: str) -> None:
                session_id, suffix = self._extract_session_path(path)
                if not session_id or suffix:
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Session route not found.")
                    return

                body = self._read_json_body()
                if body is None:
                    return
                title = str(body.get("title") or "").strip()
                if not title:
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "title is required.")
                    return

                try:
                    result = update_session_title(
                        session_id,
                        title,
                        timeout_sec=server._sync_request_timeout_sec,
                    )
                    session_payload = result.get("session") if isinstance(result, dict) else None
                    if isinstance(session_payload, dict):
                        self._send_json({"session": self._normalize_session_payload(session_payload, session_id)})
                    else:
                        self._send_json({"session": self._fetch_normalized_session(session_id)})
                except (TsAgentBridgeError, TsAgentBridgeTimeout) as exc:
                    self._send_bridge_error(exc)

            def _handle_submit_turn(self, path: str) -> None:
                session_id, suffix = self._extract_session_path(path)
                if not session_id or suffix != "/messages":
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Session message route not found.")
                    return

                body = self._read_json_body()
                content = str((body or {}).get("content") or "").strip()
                if not content:
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "content is required.")
                    return

                try:
                    job = server._turn_jobs.create_job(session_id, content)
                    snapshot, session_payload, finished = server._turn_jobs.wait_for_job(
                        session_id,
                        job.job_id,
                        server._sync_request_timeout_sec,
                    )
                    if finished:
                        if snapshot.get("status") == "failed":
                            self._send_json_error(
                                HTTPStatus.BAD_GATEWAY,
                                str(snapshot.get("summary") or "TS Agent 执行失败。"),
                                {
                                    "code": "E_TURN_FAILED",
                                    "jobId": snapshot.get("jobId"),
                                    "turnRunId": snapshot.get("turnRunId"),
                                },
                            )
                            return
                        self._send_json({"session": session_payload or self._fetch_normalized_session(session_id)})
                        return
                    self._send_json_error(
                        HTTPStatus.GATEWAY_TIMEOUT,
                        "同步等待超时，任务仍在后台执行。请改用异步接口或继续轮询当前 job 状态。",
                        {
                            "code": "E_SYNC_REQUEST_TIMEOUT",
                            "retryable": True,
                            "jobId": snapshot.get("jobId"),
                            "turnRunId": snapshot.get("turnRunId"),
                            "status": snapshot.get("status"),
                        },
                    )
                except (TsAgentBridgeError, TsAgentBridgeTimeout) as exc:
                    self._send_bridge_error(exc)

            def _handle_submit_turn_async(self, path: str) -> None:
                session_id, suffix = self._extract_session_path(path)
                if not session_id or suffix != "/messages/async":
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Async session message route not found.")
                    return

                body = self._read_json_body()
                content = str((body or {}).get("content") or "").strip()
                if not content:
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "content is required.")
                    return

                job = server._turn_jobs.create_job(session_id, content)
                self._send_json({"job": job.snapshot()}, status=HTTPStatus.ACCEPTED)

            def _handle_get_message_job(self, path: str) -> None:
                session_id, job_id = self._extract_message_job_path(path)
                if not session_id or not job_id:
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Message job route not found.")
                    return
                try:
                    job, session_payload = server._turn_jobs.get_job(session_id, job_id)
                except KeyError:
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Message job not found.")
                    return
                payload: dict[str, Any] = {"job": job}
                if session_payload is not None:
                    payload["session"] = session_payload
                self._send_json(payload)

            def _handle_attach_document(self, path: str) -> None:
                session_id, suffix = self._extract_session_path(path)
                if not session_id or suffix != "/attach-document":
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Attach document route not found.")
                    return

                content_type = self.headers.get("Content-Type", "")
                if _get_content_type(content_type) != "multipart/form-data":
                    self._send_json_error(
                        HTTPStatus.BAD_REQUEST,
                        "Content-Type must be multipart/form-data.",
                    )
                    return

                raw_body = self._read_raw_body()
                try:
                    uploaded_file = _parse_uploaded_file(content_type, raw_body)
                except ValueError as exc:
                    self._send_json_error(HTTPStatus.BAD_REQUEST, str(exc))
                    return

                original_name = Path(uploaded_file["filename"]).name
                if not original_name:
                    original_name = "upload.docx"
                if not original_name.lower().endswith(".docx"):
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "Only .docx files are supported.")
                    return

                upload_path = config.upload_dir / f"{uuid4().hex}-{original_name}"
                with upload_path.open("wb") as fh:
                    fh.write(uploaded_file["content"])

                try:
                    attach_document(
                        session_id,
                        str(upload_path),
                        timeout_sec=server._sync_request_timeout_sec,
                    )
                    session_payload = self._fetch_normalized_session(session_id)
                    self._send_json(
                        {
                            "session": session_payload,
                            "uploadedPath": str(upload_path),
                        }
                    )
                except (TsAgentBridgeError, TsAgentBridgeTimeout) as exc:
                    self._send_bridge_error(exc)

            def _handle_delete_session(self, path: str) -> None:
                session_id, suffix = self._extract_session_path(path)
                if not session_id or suffix:
                    self._send_json_error(HTTPStatus.NOT_FOUND, "Session route not found.")
                    return

                try:
                    result = delete_session(session_id, timeout_sec=server._sync_request_timeout_sec)
                    deleted_session_id = (
                        str(result.get("deletedSessionId") or session_id)
                        if isinstance(result, dict)
                        else session_id
                    )
                    self._send_json({"deletedSessionId": deleted_session_id})
                except (TsAgentBridgeError, TsAgentBridgeTimeout) as exc:
                    self._send_bridge_error(exc)

            def _handle_get_model_config(self) -> None:
                config_data = load_model_config()
                self._send_json(
                    {
                        "chat": {
                            "baseUrl": config_data.chat.base_url,
                            "apiKey": config_data.chat.api_key,
                            "model": config_data.chat.model,
                        },
                        "planner": {
                            "baseUrl": config_data.planner.base_url,
                            "apiKey": config_data.planner.api_key,
                            "model": config_data.planner.model,
                            "timeoutMs": config_data.planner.timeout_ms,
                            "stepTimeoutMs": config_data.planner.step_timeout_ms,
                            "taskTimeoutMs": config_data.planner.task_timeout_ms,
                            "pythonToolTimeoutMs": config_data.planner.python_tool_timeout_ms,
                            "maxTurns": config_data.planner.max_turns,
                            "syncRequestTimeoutMs": config_data.planner.sync_request_timeout_ms,
                            "runtimeMode": config_data.planner.runtime_mode,
                        },
                        "warnings": collect_model_config_warnings(config_data),
                    }
                )

            def _handle_save_model_config(self) -> None:
                body = self._read_json_body() or {}
                config_data = load_model_config()

                chat_body = body.get("chat") if isinstance(body.get("chat"), dict) else {}
                planner_body = body.get("planner") if isinstance(body.get("planner"), dict) else {}

                config_data.chat.base_url = str(chat_body.get("baseUrl") or config_data.chat.base_url).strip()
                config_data.chat.api_key = str(chat_body.get("apiKey") or config_data.chat.api_key).strip()
                config_data.chat.model = str(chat_body.get("model") or config_data.chat.model).strip()

                config_data.planner.base_url = str(
                    planner_body.get("baseUrl") or config_data.planner.base_url
                ).strip()
                config_data.planner.api_key = str(
                    planner_body.get("apiKey") or config_data.planner.api_key
                ).strip()
                config_data.planner.model = str(
                    planner_body.get("model") or config_data.planner.model
                ).strip()
                if "timeoutMs" in planner_body:
                    config_data.planner.timeout_ms = _read_optional_non_negative_int(
                        planner_body.get("timeoutMs"),
                        config_data.planner.timeout_ms,
                    )
                if "stepTimeoutMs" in planner_body:
                    config_data.planner.step_timeout_ms = _read_required_non_negative_int(
                        planner_body.get("stepTimeoutMs"),
                        config_data.planner.step_timeout_ms,
                    )
                if "taskTimeoutMs" in planner_body:
                    config_data.planner.task_timeout_ms = _read_optional_non_negative_int(
                        planner_body.get("taskTimeoutMs"),
                        config_data.planner.task_timeout_ms,
                    )
                if "pythonToolTimeoutMs" in planner_body:
                    config_data.planner.python_tool_timeout_ms = _read_optional_non_negative_int(
                        planner_body.get("pythonToolTimeoutMs"),
                        config_data.planner.python_tool_timeout_ms,
                    )
                if "maxTurns" in planner_body:
                    config_data.planner.max_turns = _read_required_non_negative_int(
                        planner_body.get("maxTurns"),
                        config_data.planner.max_turns,
                    )
                if "syncRequestTimeoutMs" in planner_body:
                    config_data.planner.sync_request_timeout_ms = _read_required_non_negative_int(
                        planner_body.get("syncRequestTimeoutMs"),
                        config_data.planner.sync_request_timeout_ms,
                    )

                runtime_mode = planner_body.get("runtimeMode")
                if isinstance(runtime_mode, str) and runtime_mode.strip() in {"plan_once", "react_loop"}:
                    config_data.planner.runtime_mode = runtime_mode.strip()
                elif runtime_mode is None:
                    config_data.planner.runtime_mode = config_data.planner.runtime_mode
                else:
                    config_data.planner.runtime_mode = None

                save_model_config(config_data)
                self._handle_get_model_config()

            def _fetch_normalized_session(self, session_id: str) -> dict[str, Any]:
                return server._fetch_normalized_session_sync(session_id)

            def _normalize_session_payload(self, session: dict[str, Any], session_id: str) -> dict[str, Any]:
                turns = session.get("turns", [])
                messages: list[dict[str, Any]] = []
                if isinstance(turns, list):
                    for index, turn in enumerate(turns):
                        if not isinstance(turn, dict):
                            continue
                        role = str(turn.get("role", "")).strip()
                        content = str(turn.get("content", "")).strip()
                        if not role:
                            continue
                        messages.append(
                            {
                                "messageId": f"{session_id}-{index}",
                                "sessionId": session_id,
                                "role": role,
                                "content": content,
                            }
                        )

                attached = session.get("attachedDocument")
                attached_document = dict(attached) if isinstance(attached, dict) else None

                return {
                    "sessionId": str(session.get("sessionId") or session_id),
                    "title": str(session.get("title") or session.get("sessionId") or session_id),
                    "messages": messages,
                    "attachedDocument": attached_document,
                }

            def _serve_front_asset(self, path: str) -> None:
                self._send_text(HTTPStatus.NOT_FOUND, "Web API does not serve frontend assets; use the Gradio URL.")

            def _extract_session_path(self, path: str) -> tuple[str, str]:
                prefix = "/api/sessions/"
                if not path.startswith(prefix):
                    return "", ""
                remainder = path[len(prefix):]
                if "/" not in remainder:
                    return unquote(remainder), ""
                session_id, suffix = remainder.split("/", 1)
                return unquote(session_id), "/" + suffix

            def _extract_message_job_path(self, path: str) -> tuple[str, str]:
                prefix = "/api/sessions/"
                if not path.startswith(prefix):
                    return "", ""
                remainder = path[len(prefix):]
                if "/message-jobs/" not in remainder:
                    return "", ""
                session_id, job_id = remainder.split("/message-jobs/", 1)
                return unquote(session_id), unquote(job_id)

            def _extract_template_job_id(self, path: str) -> str:
                prefix = "/api/templates/runs/"
                if not path.startswith(prefix):
                    return ""
                return unquote(path[len(prefix):])

            def _extract_formatting_job_id(self, path: str) -> str:
                prefix = "/api/workspace/format-runs/"
                if not path.startswith(prefix):
                    return ""
                job_id = path[len(prefix):]
                if "/" in job_id:
                    return ""
                return unquote(job_id)

            def _extract_formatting_download_job_id(self, path: str) -> str:
                prefix = "/api/workspace/format-runs/"
                suffix = "/download"
                if not path.startswith(prefix) or not path.endswith(suffix):
                    return ""
                return unquote(path[len(prefix):-len(suffix)])

            def _read_json_body(self) -> dict[str, Any] | None:
                raw = self._read_raw_body(default=b"{}")
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except Exception:
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "Invalid JSON body.")
                    return None
                if not isinstance(parsed, dict):
                    self._send_json_error(HTTPStatus.BAD_REQUEST, "JSON body must be an object.")
                    return None
                return parsed

            def _read_raw_body(self, default: bytes = b"") -> bytes:
                length = int(self.headers.get("Content-Length", "0") or "0")
                return self.rfile.read(length) if length > 0 else default

            def _send_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _send_json_error(
                self,
                status: HTTPStatus,
                message: str,
                extra: dict[str, Any] | None = None,
            ) -> None:
                payload: dict[str, Any] = {"message": message}
                if isinstance(extra, dict):
                    payload.update(extra)
                self._send_json({"error": payload}, status=status)

            def _send_docx_file(self, path: Path) -> None:
                body = path.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header(
                    "Content-Type",
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
                self.end_headers()
                self.wfile.write(body)

            def _send_bridge_error(self, exc: Exception) -> None:
                status = HTTPStatus.NOT_FOUND if _is_session_not_found_error(exc) else HTTPStatus.BAD_GATEWAY
                self._send_json_error(status, str(exc))

            def _send_text(self, status: HTTPStatus, text: str) -> None:
                body = text.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = self
        return RequestHandler


def find_available_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _get_content_type(content_type_header: str) -> str:
    message = Message()
    message["Content-Type"] = content_type_header
    return message.get_content_type()


def _parse_uploaded_file(content_type_header: str, body: bytes) -> dict[str, bytes | str]:
    if not body:
        raise ValueError("file upload is required.")

    parser_input = (
        f"Content-Type: {content_type_header}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
    )
    message = BytesParser(policy=policy.default).parsebytes(parser_input)
    if not message.is_multipart():
        raise ValueError("file upload is required.")

    for part in message.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        if part.get_param("name", header="content-disposition") != "file":
            continue
        filename = str(part.get_filename() or "upload.docx")
        content = part.get_payload(decode=True) or b""
        return {"filename": filename, "content": content}

    raise ValueError("file upload is required.")


def _open_file_manager(directory: Path) -> None:
    if sys.platform.startswith("win"):
        os.startfile(str(directory))  # type: ignore[attr-defined]
        return
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(directory)])
        return
    subprocess.Popen(["xdg-open", str(directory)])


__all__ = ["WebApiConfig", "WebApiServer", "find_available_port"]


def _is_session_not_found_error(exc: Exception) -> bool:
    return "E_SESSION_NOT_FOUND" in str(exc)


def _format_config_warnings(warnings: list[dict[str, Any]] | None) -> str:
    if not warnings:
        return ""
    lines = ["配置警告:"]
    for warning in warnings:
        message = str(warning.get("message") or "").strip()
        if message:
            lines.append(f"- {message}")
    return "\n".join(lines)


def _format_stage_timings(stage_timings_ms: Any) -> str | None:
    if not isinstance(stage_timings_ms, dict):
        return None
    labels = [
        ("observation_ms", "observe_docx"),
        ("classification_request_ms", "classification_request"),
        ("refinement_ms", "refinement"),
        ("validation_ms", "validation"),
        ("execution_ms", "execution"),
    ]
    parts: list[str] = []
    for key, label in labels:
        value = stage_timings_ms.get(key)
        if isinstance(value, (int, float)):
            parts.append(f"{label}={int(value)}ms")
    if not parts:
        return None
    return "stage_timings_ms: " + ", ".join(parts)


def _resolve_sync_request_timeout_sec(configured: float | None) -> float:
    if configured is not None:
        return max(float(configured), 0.0)
    timeout_ms = load_model_config().planner.sync_request_timeout_ms
    if timeout_ms is None:
        return 300.0
    return max(float(timeout_ms) / 1000.0, 0.0)


def _read_optional_non_negative_int(value: Any, fallback: int | None) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed >= 0 else fallback


def _read_required_non_negative_int(value: Any, fallback: int) -> int:
    if value is None:
        return fallback
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed >= 0 else fallback


def _normalize_template_run_warnings(raw_warnings: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_warnings, list):
        return []

    normalized: list[dict[str, Any]] = []
    for warning in raw_warnings:
        if not isinstance(warning, dict):
            continue
        code = str(warning.get("code") or "").strip()
        message = str(warning.get("message") or "").strip()
        if not code or not message:
            continue
        item: dict[str, Any] = {
            "code": code,
            "scope": "template_run",
            "message": message,
        }
        paragraph_ids = warning.get("paragraph_ids")
        if isinstance(paragraph_ids, list):
            normalized_ids = [str(paragraph_id).strip() for paragraph_id in paragraph_ids if str(paragraph_id).strip()]
            if normalized_ids:
                item["paragraphIds"] = normalized_ids
        diagnostics = warning.get("diagnostics")
        if isinstance(diagnostics, dict):
            item["diagnostics"] = dict(diagnostics)
        normalized.append(item)
    return normalized


def _extract_template_refinement_summary(
    report: dict[str, Any],
    issue: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if not isinstance(report, dict):
        return []

    classification_result = report.get("classification_result")
    if not isinstance(classification_result, dict):
        return []

    target_paragraph_ids = _normalize_issue_paragraph_ids(issue)
    diagnostics = (
        classification_result.get("diagnostics")
        if isinstance(classification_result.get("diagnostics"), dict)
        else {}
    )
    refined_paragraphs = diagnostics.get("refined_paragraphs") if isinstance(diagnostics, dict) else None

    refinement_summary: list[dict[str, Any]] = []
    if isinstance(refined_paragraphs, list):
        for item in refined_paragraphs:
            normalized = _normalize_refined_paragraph_summary(item)
            paragraph_id = str(normalized.get("paragraphId") or "").strip()
            if not paragraph_id:
                continue
            if target_paragraph_ids and paragraph_id not in target_paragraph_ids:
                continue
            refinement_summary.append(normalized)

    if refinement_summary:
        return refinement_summary

    conflicts = classification_result.get("conflicts")
    if not isinstance(conflicts, list):
        return []

    for conflict in conflicts:
        if not isinstance(conflict, dict):
            continue
        paragraph_id = str(conflict.get("paragraph_id") or "").strip()
        if not paragraph_id:
            continue
        if target_paragraph_ids and paragraph_id not in target_paragraph_ids:
            continue
        candidate_semantic_keys = _normalize_string_list(conflict.get("candidate_semantic_keys"))
        first_pass: dict[str, Any] = {"source": "conflict"}
        if candidate_semantic_keys:
            first_pass["candidateSemanticKeys"] = candidate_semantic_keys
        reason = str(conflict.get("reason") or "").strip()
        if reason:
            first_pass["reason"] = reason
        refinement_summary.append(
            {
                "paragraphId": paragraph_id,
                "firstPass": first_pass,
                "outcome": "rejected_conflict",
            }
        )

    return refinement_summary


def _normalize_issue_paragraph_ids(issue: dict[str, Any] | None) -> set[str]:
    if not isinstance(issue, dict):
        return set()
    return set(_normalize_string_list(issue.get("paragraph_ids")))


def _normalize_refined_paragraph_summary(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    summary: dict[str, Any] = {}
    paragraph_id = str(item.get("paragraph_id") or "").strip()
    if paragraph_id:
        summary["paragraphId"] = paragraph_id

    first_pass = item.get("first_pass") if isinstance(item.get("first_pass"), dict) else {}
    normalized_first_pass = _normalize_refinement_pass(first_pass, is_first_pass=True)
    if normalized_first_pass:
        summary["firstPass"] = normalized_first_pass

    second_pass = item.get("second_pass") if isinstance(item.get("second_pass"), dict) else {}
    normalized_second_pass = _normalize_refinement_pass(second_pass, is_first_pass=False)
    if normalized_second_pass:
        summary["secondPass"] = normalized_second_pass

    outcome = str(item.get("outcome") or "").strip()
    if outcome:
        summary["outcome"] = outcome
    return summary


def _normalize_refinement_pass(
    raw_pass: dict[str, Any],
    *,
    is_first_pass: bool,
) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    semantic_keys = _normalize_string_list(raw_pass.get("semantic_keys"))
    if semantic_keys:
        normalized["semanticKeys"] = semantic_keys

    semantic_key = str(raw_pass.get("semantic_key") or "").strip()
    if semantic_key:
        normalized["semanticKey"] = semantic_key

    candidate_semantic_keys = _normalize_string_list(raw_pass.get("candidate_semantic_keys"))
    if candidate_semantic_keys:
        normalized["candidateSemanticKeys"] = candidate_semantic_keys

    confidence = raw_pass.get("confidence")
    if isinstance(confidence, (int, float)):
        normalized["confidence"] = float(confidence)

    reason = str(raw_pass.get("reason") or "").strip()
    if reason:
        normalized["reason"] = reason

    if is_first_pass:
        source = str(raw_pass.get("source") or "").strip()
        if source:
            normalized["source"] = source

    return normalized


def _normalize_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    normalized: list[str] = []
    for item in value:
        text = str(item).strip()
        if text:
            normalized.append(text)
    return normalized


def _template_bridge_error_payload(message: str, bridge_error: Exception | None) -> dict[str, Any]:
    payload: dict[str, Any] = {"message": message}
    if bridge_error is None:
        return payload
    code = getattr(bridge_error, "code", None)
    stage = getattr(bridge_error, "stage", None)
    if isinstance(code, str) and code.strip():
        payload["code"] = code.strip()
    if isinstance(stage, str) and stage.strip():
        payload["stage"] = stage.strip()
    details: dict[str, Any] = {}
    stage_timings_ms = getattr(bridge_error, "stage_timings_ms", None)
    stderr_summary = getattr(bridge_error, "stderr_summary", None)
    if isinstance(stage_timings_ms, dict):
        details["stageTimingsMs"] = dict(stage_timings_ms)
    if isinstance(stderr_summary, str) and stderr_summary.strip():
        details["stderrSummary"] = stderr_summary.strip()
    if details:
        payload["details"] = details
    return payload


def _format_template_bridge_step_detail(message: str, bridge_error: Exception | None) -> str:
    if bridge_error is None:
        return message
    details = [message]
    stage_timings = _format_stage_timings(getattr(bridge_error, "stage_timings_ms", None))
    if stage_timings:
        details.append(stage_timings)
    stderr_summary = getattr(bridge_error, "stderr_summary", None)
    if isinstance(stderr_summary, str) and stderr_summary.strip():
        details.append(f"stderr: {stderr_summary.strip()}")
    return "\n".join(details)


def _format_template_issue_detail(issue: dict[str, Any] | None) -> str:
    if not isinstance(issue, dict):
        return "模板执行失败"
    code = str(issue.get("error_code") or "").strip()
    message = str(issue.get("message") or "模板执行失败").strip()
    diagnostics = issue.get("diagnostics") if isinstance(issue.get("diagnostics"), dict) else {}
    diagnostic_parts: list[str] = []
    semantic_key = str(diagnostics.get("semantic_key") or "").strip()
    numbering_prefix = str(diagnostics.get("numbering_prefix") or "").strip()
    rule_source = str(diagnostics.get("rule_source") or "").strip()
    allowed_patterns = diagnostics.get("allowed_patterns")
    if semantic_key:
        diagnostic_parts.append(f"semantic={semantic_key}")
    if numbering_prefix:
        diagnostic_parts.append(f"prefix={numbering_prefix}")
    if rule_source:
        diagnostic_parts.append(f"rule={rule_source}")
    if isinstance(allowed_patterns, list):
        normalized_patterns = [
            str(pattern).strip()
            for pattern in allowed_patterns
            if isinstance(pattern, str) and str(pattern).strip()
        ]
        if normalized_patterns:
            diagnostic_parts.append(f"allowed={', '.join(normalized_patterns)}")
    detail = f"{code}: {message}" if code else message
    if diagnostic_parts:
        return f"{detail} [{'; '.join(diagnostic_parts)}]"
    return detail


def _format_issue_detail_with_refinement_summary(
    issue: dict[str, Any] | None,
    refinement_summary: list[dict[str, Any]],
) -> str:
    detail = _format_template_issue_detail(issue)
    if not refinement_summary:
        return detail
    return f"{detail}\n{_format_refinement_summary_detail(refinement_summary)}"


def _format_refinement_summary_detail(refinement_summary: list[dict[str, Any]]) -> str:
    lines = ["诊断摘要:"]
    for item in refinement_summary:
        paragraph_id = str(item.get("paragraphId") or "").strip()
        parts: list[str] = []
        if paragraph_id:
            parts.append(f"paragraph={paragraph_id}")

        first_pass = item.get("firstPass") if isinstance(item.get("firstPass"), dict) else {}
        first_pass_text = _format_refinement_pass_summary(first_pass, include_second_pass_label=False)
        if first_pass_text:
            parts.append(f"first_pass={first_pass_text}")

        second_pass = item.get("secondPass") if isinstance(item.get("secondPass"), dict) else {}
        second_pass_text = _format_refinement_pass_summary(second_pass, include_second_pass_label=True)
        if second_pass_text:
            parts.append(f"second_pass={second_pass_text}")

        outcome = str(item.get("outcome") or "").strip()
        if outcome:
            parts.append(f"outcome={outcome}")

        if parts:
            lines.append("- " + "; ".join(parts))
    return "\n".join(lines)


def _format_refinement_pass_summary(
    refinement_pass: dict[str, Any],
    *,
    include_second_pass_label: bool,
) -> str:
    parts: list[str] = []
    semantic_keys = refinement_pass.get("semanticKeys")
    if isinstance(semantic_keys, list) and semantic_keys:
        parts.append(", ".join(str(item) for item in semantic_keys))

    semantic_key = str(refinement_pass.get("semanticKey") or "").strip()
    if semantic_key:
        parts.append(semantic_key)

    candidate_semantic_keys = refinement_pass.get("candidateSemanticKeys")
    if isinstance(candidate_semantic_keys, list) and candidate_semantic_keys:
        parts.append("candidate_keys=" + ", ".join(str(item) for item in candidate_semantic_keys))

    confidence = refinement_pass.get("confidence")
    if isinstance(confidence, (int, float)):
        parts.append(f"confidence={confidence:.2f}")

    reason = str(refinement_pass.get("reason") or "").strip()
    if reason:
        parts.append(f"reason={reason}")

    if not include_second_pass_label:
        source = str(refinement_pass.get("source") or "").strip()
        if source:
            parts.append(f"source={source}")

    return "; ".join(parts)
