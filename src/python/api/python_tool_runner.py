from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ..core.project_paths import AGENT_MEDIA_DIR


class PythonToolRunnerError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        cause: Exception | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.cause = cause

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }


def execute_tool_request(request: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise PythonToolRunnerError("E_INVALID_TOOL_REQUEST", "tool request must be an object.")

    action = _require_non_empty_string(request.get("action"), "E_INVALID_TOOL_REQUEST", "action is required.")
    tool_name = _require_non_empty_string(
        request.get("toolName"), "E_INVALID_TOOL_REQUEST", "toolName is required."
    )

    if action == "execute":
        raw_input = request.get("input")
        if not isinstance(raw_input, dict):
            raise PythonToolRunnerError(
                "E_INVALID_TOOL_REQUEST",
                "execute action requires input object.",
            )
        return _execute_tool(tool_name, raw_input)

    if action == "rollback":
        rollback_token = _require_non_empty_string(
            request.get("rollbackToken"),
            "E_INVALID_TOOL_REQUEST",
            "rollback action requires rollbackToken.",
        )
        raw_doc = request.get("doc")
        if not isinstance(raw_doc, dict):
            raise PythonToolRunnerError(
                "E_INVALID_TOOL_REQUEST",
                "rollback action requires doc object.",
            )
        return _rollback_tool(tool_name, rollback_token, raw_doc)

    raise PythonToolRunnerError("E_INVALID_TOOL_REQUEST", f"unsupported action: {action}")


def _execute_tool(tool_name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
    doc = _clone_doc(tool_input.get("doc"))
    context = tool_input.get("context")
    if not isinstance(context, dict):
        raise PythonToolRunnerError("E_INVALID_TOOL_INPUT", "tool input.context must be an object.")

    if tool_name == "inspect_document":
        return {
            "doc": doc,
            "summary": f"Inspected {len(doc.get('nodes', []))} node(s).",
        }

    if tool_name == "docx_observation":
        operation = _require_operation(tool_input)
        payload = operation["payload"]
        docx_path = _require_non_empty_string(
            payload.get("docxPath"),
            "E_INVALID_DOCX_PATH",
            "docx_observation requires operation.payload.docxPath",
        )
        try:
            state = _parse_docx_state(
                docx_path,
                media_dir=str(payload.get("mediaDir") or AGENT_MEDIA_DIR),
            )
        except Exception as exc:
            raise _classify_python_boundary_error(
                exc,
                default_code="E_PYTHON_IMPORT_FAILED",
                default_message=f"Failed to load DOCX observation parser: {exc}",
                retryable=False,
            ) from exc
        metadata = doc.setdefault("metadata", {})
        if not isinstance(metadata, dict):
            metadata = {}
            doc["metadata"] = metadata
        metadata["docxObservation"] = state
        return {
            "doc": doc,
            "summary": f"Observed docx: nodes={len(state.get('nodes', []))}",
        }

    if tool_name == "write_operation":
        operation = _require_operation(tool_input)
        dry_run = bool(context.get("dryRun"))
        target_node_ids = _read_write_operation_target_node_ids(operation)
        next_doc = _apply_write_operation(doc, operation, target_node_ids)
        summary = _build_write_operation_summary(
            operation,
            target_node_ids,
            dry_run=dry_run,
            output_docx_path=_read_output_docx_path(next_doc),
        )
        return {
            "doc": next_doc,
            "summary": summary,
        }

    if tool_name == "materialize_document":
        raise PythonToolRunnerError(
            "E_DOCX_UNSAFE_OPERATION",
            "Legacy Python DOCX writer is disabled; use the TypeScript document-kernel transaction.",
        )

    raise PythonToolRunnerError("E_TOOL_NOT_FOUND", f"Tool not found: {tool_name}")


def _rollback_tool(tool_name: str, rollback_token: str, doc: dict[str, Any]) -> dict[str, Any]:
    if tool_name not in {"materialize_document", "write_operation"}:
        return _clone_doc(doc)

    next_doc = _clone_doc(doc)
    metadata = next_doc.setdefault("metadata", {})
    if not isinstance(metadata, dict):
        metadata = {}
        next_doc["metadata"] = metadata
    metadata["lastRollbackToken"] = rollback_token
    return next_doc


def _require_operation(tool_input: dict[str, Any]) -> dict[str, Any]:
    operation = tool_input.get("operation")
    if not isinstance(operation, dict):
        raise PythonToolRunnerError("E_INVALID_OPERATION", "Write operation is required.")
    payload = operation.get("payload")
    if not isinstance(payload, dict):
        raise PythonToolRunnerError("E_INVALID_OPERATION", "operation.payload must be an object.")
    operation.setdefault("payload", payload)
    return operation


def _apply_write_operation(
    doc: dict[str, Any], operation: dict[str, Any], target_node_ids: list[str] | None = None
) -> dict[str, Any]:
    next_doc = _clone_doc(doc)
    nodes = next_doc.get("nodes")
    if not isinstance(nodes, list):
        raise PythonToolRunnerError("E_INVALID_DOCUMENT", "document.nodes must be a list.")

    operation_type = str(operation.get("type", "")).strip()
    normalized_style = _normalize_write_operation_payload(operation)
    if operation_type == "set_page_layout":
        metadata = next_doc.setdefault("metadata", {})
        if not isinstance(metadata, dict):
            metadata = {}
            next_doc["metadata"] = metadata
        metadata["page_layout"] = normalized_style
        return next_doc
    if operation_type in {"merge_paragraph", "split_paragraph"}:
        return _apply_structure_write_operation(next_doc, operation, normalized_style)

    resolved_target_ids = target_node_ids or _read_write_operation_target_node_ids(operation)
    nodes_by_id = {
        node.get("id"): node
        for node in nodes
        if isinstance(node, dict) and isinstance(node.get("id"), str) and node.get("id").strip()
    }
    for target_node_id in resolved_target_ids:
        target_node = nodes_by_id.get(target_node_id)
        if target_node is None:
            raise PythonToolRunnerError("E_TARGET_NOT_FOUND", f"Target node not found: {target_node_id}")
        style = target_node.get("style")
        if not isinstance(style, dict):
            style = {}
            target_node["style"] = style
        style.update(normalized_style)
        style["operation"] = operation_type
    return next_doc


def _normalize_write_operation_payload(operation: dict[str, Any]) -> dict[str, Any]:
    payload = operation.get("payload")
    if not isinstance(payload, dict):
        raise PythonToolRunnerError("E_INVALID_OPERATION_PAYLOAD", "operation.payload must be an object.")

    operation_type = str(operation.get("type", "")).strip()
    if operation_type == "set_font":
        font_name = _pick_non_empty_string(payload.get("font_name"), payload.get("fontName"))
        if font_name is None:
            raise PythonToolRunnerError(
                "E_INVALID_OPERATION_PAYLOAD",
                "set_font: set_font requires font_name",
            )
        return {"font_name": font_name}

    if operation_type == "set_size":
        font_size_pt = _pick_positive_number(
            payload.get("font_size_pt"),
            payload.get("fontSizePt"),
            payload.get("fontSize"),
        )
        if font_size_pt is None:
            raise PythonToolRunnerError(
                "E_INVALID_OPERATION_PAYLOAD",
                "set_size: set_size requires font_size_pt",
            )
        return {"font_size_pt": font_size_pt}

    if operation_type == "set_line_spacing":
        line_spacing = _pick_line_spacing_value(payload.get("line_spacing"))
        if line_spacing is None:
            raise PythonToolRunnerError(
                "E_INVALID_OPERATION_PAYLOAD",
                "set_line_spacing: set_line_spacing requires line_spacing as a positive number or {'mode': 'exact', 'pt': positive number}",
            )
        return {"line_spacing": line_spacing}

    if operation_type == "set_alignment":
        paragraph_alignment = _pick_non_empty_string(
            payload.get("paragraph_alignment"),
            payload.get("alignment"),
        )
        if paragraph_alignment is None:
            raise PythonToolRunnerError(
                "E_INVALID_OPERATION_PAYLOAD",
                "set_alignment: set_alignment requires paragraph_alignment",
            )
        return {"paragraph_alignment": paragraph_alignment}

    if operation_type == "set_font_color":
        font_color = _pick_hex_color(payload.get("font_color"), payload.get("fontColor"))
        if font_color is None:
            raise PythonToolRunnerError(
                "E_INVALID_OPERATION_PAYLOAD",
                "set_font_color: set_font_color requires font_color",
            )
        return {"font_color": font_color}

    if operation_type == "set_bold":
        return {"is_bold": _pick_required_bool(operation_type, "is_bold", payload.get("is_bold"), payload.get("isBold"))}

    if operation_type == "set_italic":
        return {
            "is_italic": _pick_required_bool(
                operation_type, "is_italic", payload.get("is_italic"), payload.get("isItalic")
            )
        }

    if operation_type == "set_underline":
        return {
            "is_underline": _pick_required_bool(
                operation_type, "is_underline", payload.get("is_underline"), payload.get("isUnderline")
            )
        }

    if operation_type == "set_strike":
        return {
            "is_strike": _pick_required_bool(
                operation_type, "is_strike", payload.get("is_strike"), payload.get("isStrike")
            )
        }

    if operation_type == "set_highlight_color":
        highlight_color = _pick_highlight_color(payload.get("highlight_color"), payload.get("highlightColor"))
        if highlight_color is None:
            raise PythonToolRunnerError(
                "E_INVALID_OPERATION_PAYLOAD",
                "set_highlight_color: set_highlight_color requires highlight_color",
            )
        return {"highlight_color": highlight_color}

    if operation_type == "set_all_caps":
        return {
            "is_all_caps": _pick_required_bool(
                operation_type, "is_all_caps", payload.get("is_all_caps"), payload.get("isAllCaps")
            )
        }

    if operation_type == "merge_paragraph":
        return {}

    if operation_type == "split_paragraph":
        split_offset = _pick_positive_integer(payload.get("split_offset"), payload.get("splitOffset"))
        if split_offset is None:
            raise PythonToolRunnerError(
                "E_INVALID_OPERATION_PAYLOAD",
                "split_paragraph: split_paragraph requires split_offset",
            )
        return {"split_offset": split_offset}

    return dict(payload)


def _read_write_operation_target_node_ids(operation: dict[str, Any]) -> list[str]:
    operation_type = str(operation.get("type", "")).strip()
    if operation_type == "set_page_layout":
        return []
    if operation_type in {"merge_paragraph", "split_paragraph"}:
        target_node_id = _require_non_empty_string(
            operation.get("targetNodeId"),
            "E_INVALID_OPERATION",
            "operation.targetNodeId is required.",
        )
        return [target_node_id]

    raw_target_ids = operation.get("targetNodeIds")
    if isinstance(raw_target_ids, list):
        target_node_ids = [
            value.strip()
            for value in raw_target_ids
            if isinstance(value, str) and value.strip()
        ]
        if target_node_ids:
            return target_node_ids

    target_node_id = operation.get("targetNodeId")
    if isinstance(target_node_id, str) and target_node_id.strip():
        return [target_node_id.strip()]

    raise PythonToolRunnerError(
        "E_INVALID_OPERATION",
        "operation.targetNodeId or operation.targetNodeIds is required.",
    )


def _build_write_operation_summary(
    operation: dict[str, Any],
    target_node_ids: list[str],
    *,
    dry_run: bool,
    output_docx_path: str | None = None,
) -> str:
    operation_type = str(operation.get("type", "")).strip()
    if operation_type == "set_page_layout":
        if dry_run:
            return "Dry-run: set_page_layout prepared for document."
        return "Applied set_page_layout to document."
    if operation_type == "set_line_spacing" and output_docx_path:
        if len(target_node_ids) == 1:
            if dry_run:
                return (
                    f"Dry-run: {operation_type} prepared for {target_node_ids[0]}; "
                    f"pending materialize to {output_docx_path}."
                )
            return (
                f"Applied {operation_type} to {target_node_ids[0]}; "
                f"pending materialize to {output_docx_path}."
            )
        if dry_run:
            return (
                f"Dry-run: {operation_type} prepared for {len(target_node_ids)} nodes; "
                f"pending materialize to {output_docx_path}."
            )
        return (
            f"Applied {operation_type} to {len(target_node_ids)} nodes; "
            f"pending materialize to {output_docx_path}."
        )
    if len(target_node_ids) == 1:
        if dry_run:
            return f"Dry-run: {operation_type} prepared for {target_node_ids[0]}."
        return f"Applied {operation_type} to {target_node_ids[0]}."
    if dry_run:
        return f"Dry-run: {operation_type} prepared for {len(target_node_ids)} nodes."
    return f"Applied {operation_type} to {len(target_node_ids)} nodes."


def _read_output_docx_path(doc: dict[str, Any]) -> str | None:
    metadata = doc.get("metadata")
    if not isinstance(metadata, dict):
        return None
    output_path = metadata.get("outputDocxPath")
    if not isinstance(output_path, str) or not output_path.strip():
        return None
    return output_path.strip()


def _apply_structure_write_operation(
    doc: dict[str, Any], operation: dict[str, Any], normalized_payload: dict[str, Any]
) -> dict[str, Any]:
    _ = doc, operation, normalized_payload
    raise PythonToolRunnerError(
        "E_DOCX_UNSAFE_OPERATION",
        "Legacy Python structural DOCX writer is disabled; use typed document-kernel operations.",
    )
def _parse_docx_state(
    docx_path: str | Path,
    *,
    media_dir: str | Path = AGENT_MEDIA_DIR,
    output_json_path: str | Path | None = None,
) -> dict[str, Any]:
    try:
        from ..tools.docx_observation_tool import parse_docx_to_state

        return parse_docx_to_state(
            docx_path,
            media_dir=media_dir,
            output_json_path=output_json_path,
        )
    except Exception as exc:
        raise _classify_python_boundary_error(
            exc,
            default_code="E_PYTHON_IMPORT_FAILED",
            default_message=f"Failed to load DOCX observation parser: {exc}",
            retryable=False,
        ) from exc


def _classify_python_boundary_error(
    exc: Exception,
    *,
    default_code: str,
    default_message: str,
    retryable: bool,
) -> PythonToolRunnerError:
    dependency_message = _dependency_error_message(exc)
    if dependency_message is not None:
        return PythonToolRunnerError(
            "E_PYTHON_DEPENDENCY_MISSING",
            dependency_message,
            retryable=False,
            cause=exc,
        )
    if isinstance(exc, PythonToolRunnerError):
        return exc
    return PythonToolRunnerError(default_code, default_message, retryable=retryable, cause=exc)


def _dependency_error_message(exc: BaseException) -> str | None:
    message = str(exc)
    lowered = message.lower()
    if isinstance(exc, ModuleNotFoundError):
        missing_name = getattr(exc, "name", None)
        if missing_name == "docx" or "no module named 'docx'" in lowered:
            return "python-docx is required for Python DOCX tools."
        if missing_name == "lxml" or "no module named 'lxml'" in lowered:
            return "lxml is required for Python DOCX tools."
    if "python-docx is required" in lowered or "no module named 'docx'" in lowered:
        return "python-docx is required for Python DOCX tools."
    if "lxml is required" in lowered or "no module named 'lxml'" in lowered:
        return "lxml is required for Python DOCX tools."
    return None


def run_tool_cli(input_json_path: str, output_json_path: str) -> int:
    input_path = Path(input_json_path)
    output_path = Path(output_json_path)
    try:
        request = json.loads(input_path.read_text(encoding="utf-8"))
        result = execute_tool_request(request)
        output = {"ok": True, "result": result}
        output_path.write_text(f"{json.dumps(output, ensure_ascii=False, indent=2)}\n", encoding="utf-8")
        return 0
    except PythonToolRunnerError as exc:
        output = {"ok": False, "error": exc.to_dict()}
        output_path.write_text(f"{json.dumps(output, ensure_ascii=False, indent=2)}\n", encoding="utf-8")
        return 1
    except Exception as exc:  # pragma: no cover - defensive
        output = {
            "ok": False,
            "error": {
                "code": "E_PYTHON_TOOL_FAILED",
                "message": str(exc),
                "retryable": False,
            },
        }
        output_path.write_text(f"{json.dumps(output, ensure_ascii=False, indent=2)}\n", encoding="utf-8")
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Python-backed tools for the TypeScript runtime.")
    parser.add_argument("--input-json", required=True, help="Path to request JSON")
    parser.add_argument("--output-json", required=True, help="Path to response JSON")
    args = parser.parse_args()
    return run_tool_cli(args.input_json, args.output_json)


def _clone_doc(raw_doc: Any) -> dict[str, Any]:
    if not isinstance(raw_doc, dict):
        raise PythonToolRunnerError("E_INVALID_DOCUMENT", "tool input.doc must be an object.")
    return copy.deepcopy(raw_doc)


def _require_non_empty_string(value: Any, code: str, message: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PythonToolRunnerError(code, message)
    return value.strip()


def _pick_non_empty_string(*values: Any) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _pick_positive_number(*values: Any) -> float | None:
    for value in values:
        if isinstance(value, (int, float)) and float(value) > 0:
            return float(value)
        if isinstance(value, str) and value.strip():
            try:
                parsed = float(value)
            except ValueError:
                continue
            if parsed > 0:
                return parsed
    return None


def _pick_positive_integer(*values: Any) -> int | None:
    for value in values:
        number = _pick_positive_number(value)
        if number is None:
            continue
        if float(number).is_integer():
            return int(number)
    return None


def _pick_line_spacing_value(value: Any) -> float | dict[str, Any] | None:
    multiple = _pick_positive_number(value)
    if multiple is not None:
        return float(multiple)

    if not isinstance(value, dict):
        return None
    if value.get("mode") != "exact":
        return None

    pt = _pick_positive_number(value.get("pt"))
    if pt is None:
        return None
    return {"mode": "exact", "pt": float(pt)}


def _pick_hex_color(*values: Any) -> str | None:
    for value in values:
        if not isinstance(value, str):
            continue
        normalized = value.strip().lstrip("#")
        if len(normalized) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in normalized):
            return normalized.upper()
    return None


def _pick_required_bool(operation_type: str, field_name: str, *values: Any) -> bool:
    for value in values:
        if isinstance(value, bool):
            return value
    raise PythonToolRunnerError(
        "E_INVALID_OPERATION_PAYLOAD",
        f"{operation_type}: {operation_type} requires {field_name}",
    )


def _pick_highlight_color(*values: Any) -> str | None:
    alias_map = {
        "yellow": "yellow",
        "#ffff00": "yellow",
        "ffff00": "yellow",
        "green": "green",
        "#00ff00": "green",
        "00ff00": "green",
        "cyan": "cyan",
        "#00ffff": "cyan",
        "00ffff": "cyan",
        "magenta": "magenta",
        "#ff00ff": "magenta",
        "ff00ff": "magenta",
        "blue": "blue",
        "#0000ff": "blue",
        "0000ff": "blue",
        "red": "red",
        "#ff0000": "red",
        "ff0000": "red",
        "darkblue": "darkBlue",
        "#000080": "darkBlue",
        "000080": "darkBlue",
        "darkcyan": "darkCyan",
        "#008080": "darkCyan",
        "008080": "darkCyan",
        "darkgreen": "darkGreen",
        "#008000": "darkGreen",
        "008000": "darkGreen",
        "darkmagenta": "darkMagenta",
        "#800080": "darkMagenta",
        "800080": "darkMagenta",
        "darkred": "darkRed",
        "#800000": "darkRed",
        "800000": "darkRed",
        "darkyellow": "darkYellow",
        "#808000": "darkYellow",
        "808000": "darkYellow",
        "darkgray": "darkGray",
        "#808080": "darkGray",
        "808080": "darkGray",
        "lightgray": "lightGray",
        "#c0c0c0": "lightGray",
        "c0c0c0": "lightGray",
        "black": "black",
        "#000000": "black",
        "000000": "black",
        "none": "none",
    }
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        mapped = alias_map.get(value.strip().replace(" ", "").lower())
        if mapped is not None:
            return mapped
    return None


__all__ = [
    "PythonToolRunnerError",
    "execute_tool_request",
    "run_tool_cli",
]


if __name__ == "__main__":
    raise SystemExit(main())
