from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import os
import threading
import time
import webbrowser
import socket

from src.python.webapp.gradio_app import create_app


def main() -> int:
    host = os.environ.get("DFC_WEB_HOST", "127.0.0.1")
    port_raw = os.environ.get("DFC_WEB_PORT", "0")
    try:
        port = int(port_raw)
    except ValueError:
        raise SystemExit("DFC_WEB_PORT 必须是整数")
    open_browser = os.environ.get("DFC_OPEN_BROWSER", "1").lower() not in {"0", "false", "no"}
    app = create_app()
    if not port:
        with socket.socket() as probe:
            probe.bind((host, 0))
            port = int(probe.getsockname()[1])
    app.launch(server_name=host, server_port=port, prevent_thread_lock=True, quiet=True)
    url = f"http://{host}:{port}"
    print(f"[run_gui] Gradio 已启动：{url}", flush=True)
    if open_browser:
        threading.Timer(0.2, lambda: webbrowser.open(url)).start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        try:
            app.close()
        except Exception:
            pass
        try:
            app._web_api_server.stop()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
