from __future__ import annotations

from typing import Any


RUNTIME_OUTCOME_STATUSES = {"completed", "failed", "skipped"}
RUNTIME_EVENT_TYPES = {
    "run.started",
    "node.started",
    "node.updated",
    "tool.started",
    "tool.completed",
    "tool.failed",
    "artifact.created",
    "run.interrupted",
    "run.completed",
    "run.failed",
}


def validate_runtime_payload(payload: Any) -> None:
    """Validate optional canonical runtime fields while preserving legacy payloads."""

    _walk(payload, "payload")


def _walk(value: Any, location: str) -> None:
    if isinstance(value, list):
        for index, item in enumerate(value):
            _walk(item, f"{location}[{index}]")
        return
    if not isinstance(value, dict):
        return

    if "runtimeOutcome" in value:
        _validate_outcome(value["runtimeOutcome"], f"{location}.runtimeOutcome")
    for key in ("events", "runtimeEvents"):
        if key in value:
            events = value[key]
            if not isinstance(events, list):
                raise ValueError(f"{location}.{key} must be an array")
            for index, event in enumerate(events):
                _validate_event(event, f"{location}.{key}[{index}]")
    for key, child in value.items():
        if key not in {"runtimeOutcome", "events", "runtimeEvents"}:
            _walk(child, f"{location}.{key}")


def _validate_outcome(value: Any, location: str) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"{location} must be an object")
    status = value.get("status")
    if status not in RUNTIME_OUTCOME_STATUSES:
        raise ValueError(f"{location}.status must be completed, failed, or skipped")
    if not isinstance(value.get("diagnostics"), list):
        raise ValueError(f"{location}.diagnostics must be an array")
    artifact = value.get("artifact")
    if artifact is not None and (
        not isinstance(artifact, dict)
        or not isinstance(artifact.get("kind"), str)
        or not artifact["kind"].strip()
        or not isinstance(artifact.get("path"), str)
        or not artifact["path"].strip()
    ):
        raise ValueError(f"{location}.artifact must contain non-empty kind and path")


def _validate_event(value: Any, location: str) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"{location} must be an object")
    required = ("schema_version", "event_id", "run_id", "thread_id", "seq", "occurred_at", "type", "source", "payload")
    missing = [key for key in required if key not in value]
    if missing:
        raise ValueError(f"{location} missing required fields: {', '.join(missing)}")
    if value["schema_version"] != 1 or not isinstance(value["event_id"], str) or not value["event_id"].strip():
        raise ValueError(f"{location} has invalid schema_version or event_id")
    if any(not isinstance(value[key], str) or not value[key].strip() for key in ("run_id", "thread_id", "occurred_at", "source")):
        raise ValueError(f"{location} has invalid identity fields")
    if not isinstance(value["seq"], int) or value["seq"] < 0 or value["type"] not in RUNTIME_EVENT_TYPES:
        raise ValueError(f"{location} has invalid sequence or type")


__all__ = ["validate_runtime_payload"]
