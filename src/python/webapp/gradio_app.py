from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ..gui.web_api import WebApiConfig, WebApiServer
from .api_client import ApiClient, ApiClientError


def _format_result(payload: Any) -> str:
    if isinstance(payload, str):
        return payload
    try:
        return json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    except Exception:
        return str(payload)


def create_app(*, api_server: WebApiServer | None = None):
    """Create the Gradio Blocks application.

    The UI talks exclusively to the existing local Web API through ``ApiClient``;
    runtime and document-kernel code are intentionally kept behind that boundary.
    """
    try:
        import gradio as gr
    except ImportError as exc:  # pragma: no cover - exercised by launcher preflight
        raise RuntimeError("缺少 Gradio 依赖，请执行 pip install -e \".[gui]\"") from exc

    server = api_server or WebApiServer(WebApiConfig(host="127.0.0.1", port=0))
    if api_server is None:
        server.start()
    client = ApiClient(server.base_url)

    with gr.Blocks(title="Document Format Correction") as app:
        session_state = gr.State("")
        document_state = gr.State("")
        job_state = gr.State("")

        gr.Markdown("# Document Format Correction\n本地 Gradio 工作台")
        with gr.Tabs():
            with gr.Tab("聊天"):
                try:
                    chat = gr.Chatbot(type="messages", label="对话")
                except TypeError:  # Gradio 6 removed the legacy ``type`` kwarg.
                    chat = gr.Chatbot(label="对话")
                chat_input = gr.Textbox(label="消息", placeholder="描述需要处理的文档任务")
                with gr.Row():
                    new_session = gr.Button("新建会话")
                    send = gr.Button("发送", variant="primary")
                chat_status = gr.Markdown()

                def create_session():
                    result = client.create_session()
                    sid = str(result.get("sessionId") or result.get("session", {}).get("sessionId", ""))
                    return sid, [], f"会话已创建：`{sid}`"

                def send_message(message: str, sid: str, history: list[dict[str, Any]] | None):
                    if not sid:
                        created = client.create_session()
                        sid = str(created.get("sessionId") or created.get("session", {}).get("sessionId", ""))
                    if not message or not message.strip():
                        return history or [], sid, "请输入消息"
                    try:
                        result = client.send_message(sid, message.strip(), poll=True)
                        reply = result.get("reply") or result.get("summary") or result.get("session", {}).get("messages", [{}])[-1].get("content", "")
                        items = list(history or [])
                        items.extend([{"role": "user", "content": message}, {"role": "assistant", "content": str(reply)}])
                        return items, sid, _format_result(result)
                    except ApiClientError as exc:
                        return history or [], sid, f"失败（{exc.code}）：{exc}"

                new_session.click(create_session, outputs=[session_state, chat, chat_status])
                send.click(send_message, inputs=[chat_input, session_state, chat], outputs=[chat, session_state, chat_status])

            with gr.Tab("格式化"):
                fmt_file = gr.File(label="DOCX 文档", file_types=[".docx"], type="filepath")
                fmt_prompt = gr.Textbox(label="格式化要求")
                fmt_run = gr.Button("运行格式化", variant="primary")
                fmt_output = gr.Markdown()
                fmt_download = gr.File(label="结果下载")

                def run_format(path: str | None, prompt: str):
                    if not path:
                        return "请选择 DOCX 文件", None
                    try:
                        result = client.run_format(path, prompt)
                        return _format_result(result), client.download_ref(result)
                    except ApiClientError as exc:
                        return f"失败（{exc.code}）：{exc}", None

                fmt_run.click(run_format, inputs=[fmt_file, fmt_prompt], outputs=[fmt_output, fmt_download])

            with gr.Tab("模板"):
                tpl_doc = gr.File(label="文档", file_types=[".docx"], type="filepath")
                tpl_file = gr.File(label="模板 JSON", file_types=[".json"], type="filepath")
                tpl_run = gr.Button("运行模板", variant="primary")
                tpl_output = gr.Markdown()
                tpl_download = gr.File(label="结果下载")

                def run_template(doc: str | None, template: str | None):
                    if not doc or not template:
                        return "请选择文档和模板", None
                    try:
                        result = client.run_template(doc, template)
                        return _format_result(result), client.download_ref(result)
                    except ApiClientError as exc:
                        return f"失败（{exc.code}）：{exc}", None

                tpl_run.click(run_template, inputs=[tpl_doc, tpl_file], outputs=[tpl_output, tpl_download])

            with gr.Tab("历史"):
                history_btn = gr.Button("刷新历史")
                history = gr.JSON(label="会话与任务历史")
                history_btn.click(lambda: client.history(), outputs=history)

            with gr.Tab("设置"):
                settings = gr.JSON(value={"host": "127.0.0.1", "openBrowser": True}, label="运行设置")
                settings_btn = gr.Button("读取模型配置")
                settings_btn.click(lambda: client.settings(), outputs=settings)

    app._web_api_server = server  # type: ignore[attr-defined]
    app._api_client = client  # type: ignore[attr-defined]
    return app


if __name__ == "__main__":  # pragma: no cover
    app = create_app()
    app.launch(server_name=os.environ.get("DFC_WEB_HOST", "127.0.0.1"), server_port=int(os.environ.get("DFC_WEB_PORT", "7860")))
