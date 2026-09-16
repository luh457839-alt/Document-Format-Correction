"""Small, dependency-free client for the local workspace Web API."""

from __future__ import annotations

import json
import mimetypes
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from ..api.runtime_contracts import validate_runtime_payload

TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "waiting_user", "skipped"})


class ApiClientError(RuntimeError):
    """Transport, HTTP, payload or runtime-outcome failure."""

    def __init__(self, message: str, *, code: str = "web_api_error", status: int | None = None, payload: Any = None):
        super().__init__(message)
        self.code, self.status, self.payload = code, status, payload


@dataclass(frozen=True)
class ArtifactDownloadRef:
    url: str
    filename: str = "output.docx"


def validate_runtime_response(payload: Any) -> Any:
    """Validate optional canonical runtime fields and return the original payload."""
    try:
        validate_runtime_payload(payload)
    except (TypeError, ValueError) as exc:
        raise ApiClientError(f"Web API 返回的 runtime 契约无效：{exc}", code="invalid_runtime_payload", payload=payload) from exc
    return payload


def _quote(value: str) -> str:
    return urllib.parse.quote(str(value), safe="")


class ApiClient:
    """Synchronous API client used by Gradio callbacks."""

    def __init__(self, base_url: str = "http://127.0.0.1:7860", *, timeout: float = 30.0, poll_interval: float = 0.25, opener: Callable[..., Any] | None = None):
        base_url = str(base_url or "").strip()
        if not base_url:
            raise ValueError("base_url is required")
        self.base_url = base_url.rstrip("/")
        self.timeout = max(float(timeout), 0.01)
        self.poll_interval = max(float(poll_interval), 0.0)
        self._opener = opener or urllib.request.urlopen

    def _url(self, path: str) -> str:
        return path if path.startswith(("http://", "https://")) else f"{self.base_url}/{path.lstrip('/')}"

    def _request_raw(self, method: str, path: str, *, body: bytes | None = None, headers: Mapping[str, str] | None = None, timeout: float | None = None) -> tuple[int, Mapping[str, str], bytes]:
        request = urllib.request.Request(self._url(path), data=body, method=method.upper(), headers={"Accept": "application/json", **dict(headers or {})})
        try:
            with self._opener(request, timeout=self.timeout if timeout is None else timeout) as response:
                return int(getattr(response, "status", response.getcode())), response.headers, response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                payload = {}
            error = payload.get("error") if isinstance(payload, dict) and isinstance(payload.get("error"), dict) else payload if isinstance(payload, dict) else {}
            message = str(error.get("message") or f"Web API 请求失败（HTTP {exc.code}）")
            raise ApiClientError(message, code=str(error.get("code") or "http_error"), status=exc.code, payload=payload) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ApiClientError(f"无法连接 Web API：{exc}", code="provider_unavailable") from exc

    @staticmethod
    def _decode_json(raw: bytes) -> Any:
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiClientError("Web API 返回了无效 JSON", code="invalid_payload") from exc

    def _request_json(self, method: str, path: str, payload: Mapping[str, Any] | None = None) -> Any:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json; charset=utf-8"} if payload is not None else {}
        _, _, raw = self._request_raw(method, path, body=body, headers=headers)
        return validate_runtime_response(self._decode_json(raw))

    @staticmethod
    def _job(payload: Any) -> dict[str, Any]:
        if isinstance(payload, dict) and isinstance(payload.get("job"), dict):
            return payload["job"]
        return payload if isinstance(payload, dict) else {}

    def health(self) -> dict[str, Any]:
        return self._request_json("GET", "/api/health")

    def create_session(self, session_id: str | None = None) -> dict[str, Any]:
        result = self._request_json("POST", "/api/sessions", {"sessionId": session_id} if session_id else {})
        session = result.get("session") if isinstance(result, dict) else None
        if not isinstance(session, dict) or not str(session.get("sessionId") or "").strip():
            raise ApiClientError("响应缺少 sessionId", code="invalid_payload", payload=result)
        return result

    def fetch_session(self, session_id: str) -> dict[str, Any]:
        return self._request_json("GET", f"/api/sessions/{_quote(session_id)}")

    def send_message(self, session_id: str, content: str, *, poll: bool = True, timeout: float = 120.0) -> dict[str, Any]:
        if not str(content or "").strip():
            raise ValueError("content is required")
        result = self._request_json("POST", f"/api/sessions/{_quote(session_id)}/messages/async", {"content": content})
        if not poll:
            return result
        job_id = str(self._job(result).get("jobId") or "").strip()
        if not job_id:
            raise ApiClientError("响应缺少消息 jobId", code="invalid_payload", payload=result)
        return self._poll_job(f"/api/sessions/{_quote(session_id)}/message-jobs/{_quote(job_id)}", timeout=timeout, initial=result, require_artifact=False)

    def _upload(self, path: str, file_path: str | os.PathLike[str]) -> dict[str, Any]:
        source = Path(file_path)
        if not source.is_file():
            raise ApiClientError(f"文件不存在：{source}", code="input_not_found")
        boundary = f"----DFC{os.urandom(12).hex()}"
        content_type = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{source.name}\"\r\nContent-Type: {content_type}\r\n\r\n").encode() + source.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        _, _, raw = self._request_raw("POST", path, body=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        result = validate_runtime_response(self._decode_json(raw))
        if not isinstance(result, dict):
            raise ApiClientError("上传响应格式无效", code="invalid_payload", payload=result)
        return result

    def upload_workspace_document(self, file_path: str | os.PathLike[str]) -> dict[str, Any]:
        return self._upload("/api/workspace/documents", file_path)

    def upload_template_document(self, file_path: str | os.PathLike[str]) -> dict[str, Any]:
        return self._upload("/api/templates/import-document", file_path)

    def attach_document(self, session_id: str, file_path: str | os.PathLike[str]) -> dict[str, Any]:
        return self._upload(f"/api/sessions/{_quote(session_id)}/attach-document", file_path)

    def default_config(self) -> dict[str, Any]:
        return self._request_json("GET", "/api/workspace/default-config")

    def run_format(self, document_path: str, prompt: str = "", *, config: dict[str, Any] | None = None, document_id: str | None = None, template_id: str | None = None, poll: bool = True, timeout: float = 300.0) -> dict[str, Any]:
        doc_id = str(document_id or "").strip()
        if not doc_id:
            uploaded = self.upload_workspace_document(document_path)
            document = uploaded.get("document") if isinstance(uploaded.get("document"), dict) else uploaded
            doc_id = str(document.get("documentId") or "").strip() if isinstance(document, dict) else ""
            if not doc_id:
                raise ApiClientError("上传响应缺少 documentId", code="invalid_payload", payload=uploaded)
        if config is None:
            defaults = self.default_config()
            config = defaults.get("config") if isinstance(defaults.get("config"), dict) else None
        if not isinstance(config, dict):
            raise ApiClientError("格式化请求缺少 config", code="invalid_payload")
        body: dict[str, Any] = {"documentId": doc_id, "config": config}
        if str(prompt or "").strip():
            body["commandText"] = str(prompt).strip()
        if template_id:
            body["templateId"] = template_id
        result = self._request_json("POST", "/api/workspace/format-runs", body)
        if not poll:
            return result
        job_id = str(self._job(result).get("jobId") or "").strip()
        if not job_id:
            raise ApiClientError("响应缺少格式化 jobId", code="invalid_payload", payload=result)
        return self.poll_formatting_run(job_id, timeout=timeout, initial=result)

    def poll_formatting_run(self, job_id: str, *, timeout: float = 300.0, initial: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._poll_job(f"/api/workspace/format-runs/{_quote(job_id)}", timeout=timeout, initial=initial, require_artifact=True)

    def run_template(self, document_path: str, template_path: str, *, poll: bool = True, timeout: float = 300.0) -> dict[str, Any]:
        result = self._request_json("POST", "/api/templates/runs", {"documentPath": str(document_path), "templatePath": str(template_path)})
        if not poll:
            return result
        job_id = str(self._job(result).get("jobId") or "").strip()
        if not job_id:
            raise ApiClientError("响应缺少模板 jobId", code="invalid_payload", payload=result)
        return self.poll_template_run(job_id, timeout=timeout, initial=result)

    def poll_template_run(self, job_id: str, *, timeout: float = 300.0, initial: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._poll_job(f"/api/templates/runs/{_quote(job_id)}", timeout=timeout, initial=initial, require_artifact=True)

    def _poll_job(self, path: str, *, timeout: float, initial: dict[str, Any] | None, require_artifact: bool) -> dict[str, Any]:
        deadline = time.monotonic() + max(float(timeout), 0.0)
        result = initial
        while True:
            if result is None:
                result = self._request_json("GET", path)
            job = self._job(result)
            status = str(job.get("status") or result.get("status") or "").strip().lower()
            outcome = result.get("runtimeOutcome") if isinstance(result.get("runtimeOutcome"), dict) else job.get("runtimeOutcome")
            outcome_status = str(outcome.get("status") or "").strip().lower() if isinstance(outcome, dict) else ""
            if outcome_status in {"failed", "skipped"}:
                self._raise_runtime_failure(result, outcome_status)
            if status in TERMINAL_JOB_STATUSES:
                if status != "completed":
                    self._raise_runtime_failure(result, status)
                if require_artifact and not self.artifact_path(result):
                    raise ApiClientError("任务已完成但没有可下载 artifact", code="no_artifact", payload=result)
                return result
            if time.monotonic() >= deadline:
                raise ApiClientError("任务轮询超时", code="poll_timeout", payload=result)
            if self.poll_interval:
                time.sleep(min(self.poll_interval, max(0.0, deadline - time.monotonic())))
            result = None

    def _raise_runtime_failure(self, payload: dict[str, Any], status: str) -> None:
        job = self._job(payload)
        outcome = payload.get("runtimeOutcome") if isinstance(payload.get("runtimeOutcome"), dict) else job.get("runtimeOutcome")
        error = job.get("error") if isinstance(job.get("error"), dict) else payload.get("error")
        code = str((error or {}).get("code") or (outcome or {}).get("status") or f"runtime_{status}")
        summary = str((outcome or {}).get("summary") or job.get("summary") or (error or {}).get("message") or f"任务{status}")
        raise ApiClientError(summary, code=code, payload=payload)

    @staticmethod
    def artifact_path(payload: Mapping[str, Any] | None) -> str | None:
        if not isinstance(payload, Mapping):
            return None
        job = payload.get("job") if isinstance(payload.get("job"), Mapping) else payload
        outcome = payload.get("runtimeOutcome") if isinstance(payload.get("runtimeOutcome"), Mapping) else job.get("runtimeOutcome") if isinstance(job, Mapping) else None
        artifact = outcome.get("artifact") if isinstance(outcome, Mapping) else None
        for candidate in (artifact.get("path") if isinstance(artifact, Mapping) else None, job.get("outputPath") if isinstance(job, Mapping) else None, payload.get("outputPath")):
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return None

    def download_url(self, payload: Mapping[str, Any] | None) -> str | None:
        if not isinstance(payload, Mapping):
            return None
        job = payload.get("job") if isinstance(payload.get("job"), Mapping) else payload
        if str(job.get("status") or payload.get("status") or "").lower() != "completed" or not self.artifact_path(payload):
            return None
        explicit = job.get("downloadUrl") or payload.get("downloadUrl")
        if isinstance(explicit, str) and explicit.strip():
            return self._url(explicit.strip())
        job_id = str(job.get("jobId") or "").strip()
        if job_id and str(job.get("sessionId") or "") != "templates":
            return self._url(f"/api/workspace/format-runs/{_quote(job_id)}/download")
        return None

    def download_ref(self, payload: Mapping[str, Any] | None) -> str | None:
        if not isinstance(payload, Mapping):
            return None
        job = payload.get("job") if isinstance(payload.get("job"), Mapping) else payload
        if str(job.get("status") or payload.get("status") or "").lower() != "completed":
            return None
        path = self.artifact_path(payload)
        if path and Path(path).is_file() and Path(path).stat().st_size > 0:
            return path
        return self.download_url(payload)

    def download_artifact(self, payload: Mapping[str, Any], destination: str | os.PathLike[str] | None = None) -> str:
        url = self.download_url(payload)
        if not url:
            raise ApiClientError("任务没有可下载 artifact", code="no_artifact", payload=payload)
        _, _, raw = self._request_raw("GET", url)
        if not raw:
            raise ApiClientError("下载 artifact 为空", code="no_artifact", payload=payload)
        if destination is None:
            fd, destination = tempfile.mkstemp(prefix="dfc-output-", suffix=".docx")
            os.close(fd)
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return str(target)

    def history(self) -> dict[str, Any]:
        sessions = self._request_json("GET", "/api/sessions")
        workspace = self._request_json("GET", "/api/workspace/history")
        return {"sessions": sessions.get("sessions", []) if isinstance(sessions, dict) else [], "workspace": workspace.get("runs", []) if isinstance(workspace, dict) else []}

    def settings(self) -> dict[str, Any]:
        return self._request_json("GET", "/api/model-config")

    def save_settings(self, settings: Mapping[str, Any]) -> dict[str, Any]:
        return self._request_json("PUT", "/api/model-config", dict(settings))

    def runtime_events(self, run_id: str, after_seq: int | None = None) -> dict[str, Any]:
        query = f"?afterSeq={int(after_seq)}" if after_seq is not None else ""
        return self._request_json("GET", f"/api/runtime-events/{_quote(run_id)}{query}")


__all__ = ["ApiClient", "ApiClientError", "ArtifactDownloadRef", "validate_runtime_response"]
