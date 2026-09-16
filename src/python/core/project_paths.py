from __future__ import annotations

import os
from pathlib import Path


def _discover_project_root() -> Path:
    """Derive the true project root regardless of where this file is installed.

    Resolution order:
      1. ``DFC_PROJECT_ROOT`` environment variable (explicit override).
      2. Walk upward from this file looking for ``pyproject.toml``.
      3. Legacy fallback: ``parents[3]`` (original layout assumption).
    """
    env_override = os.environ.get("DFC_PROJECT_ROOT", "").strip()
    if env_override:
        return Path(env_override).resolve()

    here = Path(__file__).resolve()
    for candidate in [here.parent, *here.parents]:
        if (candidate / "pyproject.toml").is_file():
            return candidate

    # Fallback for the current source layout:
    # <root>/src/python/core/project_paths.py
    return here.parents[3]


PROJECT_ROOT = _discover_project_root()
SRC_ROOT = PROJECT_ROOT / "src"
PYTHON_ROOT = SRC_ROOT / "python"
TS_ROOT = SRC_ROOT / "ts"
LANGGRAPH_TS_ROOT = SRC_ROOT / "langgraph-ts"
TS_DIST_ROOT = TS_ROOT / "dist"
SESSION_CLI_PATH = TS_DIST_ROOT / "langgraph-ts" / "runtime" / "session-cli.js"
FORMAT_CLI_PATH = TS_DIST_ROOT / "langgraph-ts" / "runtime" / "format-cli.js"
TEMPLATE_CLI_PATH = TS_DIST_ROOT / "langgraph-ts" / "runtime" / "template-cli.js"
FRONTEND_ROOT = SRC_ROOT / "frontend"
FRONTEND_DIST_DIR = FRONTEND_ROOT / "dist"
FRONTEND_INDEX_HTML = FRONTEND_DIST_DIR / "index.html"
CONFIG_PATH = PROJECT_ROOT / "config.json"
SESSIONS_DIR = PROJECT_ROOT / "sessions"
OUTPUT_DIR = PROJECT_ROOT / "output"
AGENT_WORKSPACE_DIR = PROJECT_ROOT / "agent_workspace"
AGENT_MEDIA_DIR = AGENT_WORKSPACE_DIR / "media"
TMP_DIR = PROJECT_ROOT / ".tmp"


__all__ = [
    "PROJECT_ROOT",
    "SRC_ROOT",
    "PYTHON_ROOT",
    "TS_ROOT",
    "LANGGRAPH_TS_ROOT",
    "TS_DIST_ROOT",
    "SESSION_CLI_PATH",
    "FORMAT_CLI_PATH",
    "TEMPLATE_CLI_PATH",
    "FRONTEND_ROOT",
    "FRONTEND_DIST_DIR",
    "FRONTEND_INDEX_HTML",
    "CONFIG_PATH",
    "SESSIONS_DIR",
    "OUTPUT_DIR",
    "AGENT_WORKSPACE_DIR",
    "AGENT_MEDIA_DIR",
    "TMP_DIR",
]
