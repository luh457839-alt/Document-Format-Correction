# 基于智能体的课程设计报告格式审查与修复系统

新项目位于 [course_review](course_review/README.md)。启动后浏览器访问 http://127.0.0.1:8765 。参见 [独立测试集人工复核](course_review/notes/人工复核.md)、[开发实录](course_review/notes/开发实录.md) 与 [实验数据](course_review/experiments/)。

~~~powershell
.\.venv\Scripts\python.exe -m course_review
~~~

工作台启动时载入本机保存的模型配置。首次配置和切换站点见[模型接入](course_review/README.md#模型接入)。

## 已归档版本 · 文档格式修正 Agent V0.4.0

以下为旧项目说明。旧版本保存在本地 `archive/DFC-613862e.bundle`，可在仓库根目录执行 `git clone --branch main archive/DFC-613862e.bundle ../DFC-legacy` 恢复。

文档格式修正 Agent 是一个面向本地桌面场景的 DOCX 处理系统。它把对话式交互、文档观察、结构理解、格式修改、模板执行和结果导出收敛到同一条本地主链里，适合需要“用自然语言整理 Word 文档”的场景。

## 当前版本定位

`0.4.0` 版本对应当前仓库的真实形态，而不是历史设想：

- 它是本地桌面应用，不是在线 SaaS。
- 当前系统形态是“`src/python/` Python 宿主 + `src/langgraph-ts/` LangGraph 主链”。`archive/legacy/` 只保存历史材料，不参与启动、bridge 或写回。
- 仓库当前仍处于施工中，重构在持续推进，当前 README 只描述已落地的真实能力。
- 旧 Python host、旧前端和旧 TypeScript runtime 已归档到历史目录，现役代码不从中导入。
- 新实现主战场是 `src/langgraph-ts/`，当前已承载文档解析、投影、provider adapter、runtime graph、模板分类、写类 Tool 编译与真实 DOCX 物化主链。
- TypeScript 负责会话状态、模式判定、规划、执行编排、任务审计和运行预算。
- Python 负责 Gradio Web UI、本地 Web API、TS CLI 桥接和只读 observation；最终 DOCX 物化只由 TypeScript document kernel 完成。
- 文档 observation 已统一到一份共享 schema，Python 路径和 TS 原生 fallback 都向上暴露同一结构。
- 普通会话、格式化任务和模板任务共享同一套 Python 宿主，但 runtime 入口仍分三类维护：
  - 普通会话：LangGraph session bridge，调用 `src/ts/dist/langgraph-ts/runtime/session-cli.js`。
  - 格式化任务：LangGraph format runtime，调用 `src/ts/dist/langgraph-ts/runtime/format-cli.js`。
  - 模板任务：LangGraph template bridge，调用 `src/ts/dist/langgraph-ts/runtime/template-cli.js`。

本次 `0.4.0` 迭代补齐了当前主链的关键能力：

- `projection_intent` 已进入 runtime 输入与状态，`focus_regex_probe`、chat/template 预算和邻域窗口会真实影响投影构建。
- `chat_projection` 已支持预算估算、焦点优先和固定降级顺序；超预算或 traceability / 顺序失配会返回结构化失败，而不是静默继续。
- `template_projection` 已支持分类必需字段保留、批次拆分、预算降级与失败保护；`template_classifier` 真实消费 `template_projection.batches`，不再信任 `template_config.semantic_tags`。
- provider 侧 `write_document` schema 已收紧，`semantic_selector` 当前只正式支持 `title_like_paragraphs` 和 `body_like_paragraphs`，语义 payload 也只接受受限字段。
- provider `read -> write` 回放现在会返回 `chat_projection` / `template_projection` 摘要；runtime 对 `E_GRAPH_RECURSION_LIMIT` 和 provider 兼容性失败会保留结构化 diagnostics。
- 共享写入链路默认会跳过“结构上命中但没有可写 text run”的段落，而不是整次任务直接失败。
- `paragraph_ids`、`body`、`heading`、`list_item` 等段落级目标现在统一采用“过滤可写目标后继续执行”的语义。
- 当目标全部不可写时，系统会明确返回“过滤后没有可写目标”，而不是误报为可写性硬错误。
- 聊天子系统与模板子系统共用这套策略，并在执行产物中保留跳过段落诊断信息。

当前还需要明确一个未解决问题：

- 模板修改系统在部分文档上仍存在“解析后写回 DOCX 文件损坏”的问题。
- 这个问题尚未修复，模板工作区当前更适合在测试副本上验证，不应直接视为稳定的生产写回链路。
- 使用模板修改后，必须人工打开输出文件复核结构与内容是否正常。

## 能力概览

- 会话管理：创建、切换、重命名、删除会话。
- 文档绑定：将当前 DOCX 附加到会话，并在后续轮次持续复用。
- 文档理解：总结结构、回答关于文档内容或格式的问题。
- 模式判定：自动区分 `chat`、`inspect`、`execute` 以及需要先澄清的场景。
- 格式执行：支持字体、字号、行距、颜色、对齐、加粗、斜体、下划线、删除线、高亮、全大写、段前段后、首行缩进、页面设置等能力。
- 结构操作：支持批量范围写入，也支持段落合并与拆分。
- 语义写入：`semantic_selector` 当前正式支持 `title_like_paragraphs` 和 `body_like_paragraphs`，可用于标题候选识别和“标题同步正文字体”等受限语义写入。
- 投影系统：chat/template 两条链路都会先构建投影，并支持预算、降级、批次与结构化 diagnostics。
- 模板工作区：支持导入 DOCX、选择 JSON 模板、启动模板任务并打开输出结果。
- 本地 API：支持同步消息、异步消息、任务状态轮询、模板任务轮询和配置读写。

## 仓库结构

- `src/langgraph-ts/`：当前 LangGraph runtime 源码，包含 document-core、contracts、projections、model、runtime、tooling 以及分层回归测试。
- `src/python/`：唯一现役 Python host，承载桌面 GUI、本地 Web API 和三个轻量 bridge。
- `src/ts/`：TypeScript package/build harness，负责依赖、Vitest、tsconfig 和 `dist/` 产物，不承载 runtime 源码。
- `src/python/webapp/`：Gradio Web 前端与 API client。
- 历史归档目录：仅供迁移追溯，不允许作为新运行时依赖或 fallback。
- `docs/`：用户与开发者文档。
- `tests/`：根级 Python 测试与回归测试。

## 环境要求

- Python 3.10 或更高版本
- Node.js（建议使用当前 LTS）
- `python-docx`
- `lxml`
- Web UI 场景额外需要 `gradio`

安装 Python 依赖时：

```powershell
pip install -e .
pip install -e ".[gui]"
```

## 快速开始

### Windows 一键安装

仓库根目录提供了 `install_windows.bat`：

```powershell
.\install_windows.bat
```

安装器会自动完成以下事项：

- 创建项目本地虚拟环境 `.venv`
- 安装 Python 核心依赖与 GUI 依赖
- 安装并构建 `src/ts`
- 若 `config.json` 不存在，则从 `config.example.json` 自动生成

如需安装完成后立即尝试启动：

```powershell
.\install_windows.bat --launch
```

### 手动安装

1. 安装 Python 依赖

```powershell
pip install -e .
pip install -e ".[gui]"
```

2. 构建 TypeScript Agent

```powershell
cd src/ts
npm install
npm run build
```

3. Gradio 前端由 Python 启动器直接提供，无需单独构建。

### 配置模型

首次运行会自动生成根目录 `config.json`。也可以手动复制示例配置：

```powershell
Copy-Item config.example.json config.json
```

当前配置分为两组：

- `chat`：负责聊天、问答和非执行型回复
- `planner`：负责规划、执行、模板分类和运行预算

配置示例：

```json
{
  "chat": {
    "base_url": "http://localhost:8080/v1",
    "api_key": "sk-...",
    "model": "model_name"
  },
  "planner": {
    "base_url": "http://localhost:8080/v1",
    "api_key": "sk-...",
    "model": "model_name",
    "timeout_ms": null,
    "step_timeout_ms": 60000,
    "task_timeout_ms": null,
    "python_tool_timeout_ms": null,
    "max_turns": 24,
    "sync_request_timeout_ms": 300000,
    "max_retries": 0,
    "temperature": 0.0,
    "use_json_schema": false,
    "schema_strict": null,
    "compat_mode": "auto",
    "runtime_mode": "react_loop"
  }
}
```

其中最常用的字段是：

- `planner.step_timeout_ms`：默认单步执行预算
- `planner.task_timeout_ms`：整轮任务总预算
- `planner.python_tool_timeout_ms`：单次 Python 工具调用预算
- `planner.max_turns`：`react_loop` 的最大轮数
- `planner.sync_request_timeout_ms`：同步 HTTP 等待上限
- `planner.runtime_mode`：`plan_once` 或 `react_loop`
- `planner.use_json_schema`：为 `false` 时会强制走纯文本 JSON 模式，不发送 `response_format`
- `planner.compat_mode`：`auto` 会对兼容性后端自动放宽 schema 依赖，`strict` 会保留严格失败语义

如果你使用的是 DeepSeek 或其他 OpenAI-compatible 网关，并且上游返回了 `response_format` / `json_schema` 不支持之类的 4xx：

- 先把 `planner.use_json_schema` 显式设为 `false`
- 保持 `planner.compat_mode = "auto"`，runtime 判路和 structured 请求会在 schema 被拒绝时自动重试一次不带 `response_format` 的请求
- 如果你需要严格检查上游兼容性，再切到 `planner.compat_mode = "strict"`

## 启动方式

推荐使用带启动前检查的启动器：

```powershell
python scripts/launch_gui.py
```

Windows 下也可以直接运行：

```powershell
launch_gui.bat
```

启动器会检查：

- `gradio`
- `node` 是否可用
- `config.json` 是否存在
- `src/ts/dist/langgraph-ts/runtime/session-cli.js` 是否存在
- `src/ts/dist/langgraph-ts/runtime/format-cli.js` 是否可由当前构建生成
- `src/ts/dist/langgraph-ts/runtime/template-cli.js` 是否存在
- `src/langgraph-ts` 是否比 `src/ts/dist/langgraph-ts` 更新

## 典型使用流程

1. 启动桌面应用。
2. 创建新会话或切换到已有会话。
3. 在设置面板确认 `chat` 和 `planner` 模型配置可用。
4. 选择一个 `.docx` 文件。
5. 输入需求，例如“把正文改成宋体、小四、1.5 倍行距，标题加粗居中”。
6. 点击发送。
7. 在消息区查看进度和结果，并到 `output/` 查找生成文档。

需要特别注意两点：

- 选中文件后，前端会先把文件保存在“待发送”状态，真正导入发生在点击发送时。
- 即使只选文件、不输入文本，也可以发送；前端会自动补一条内部引导语。

## 模板工作区

当前前端内置 `/templates` 工作区，面向固定格式或模板化改写场景。

模板链路支持：

- 扫描根目录 `templates/` 下的 JSON 模板
- 导入待处理 DOCX
- 发起模板任务
- 轮询模板任务状态
- 打开模板输出目录

如果你处理的是“合同模板套用”“指定语义块统一样式”这类稳定场景，优先考虑模板工作区而不是自由对话。

但当前模板链路有一个必须提前知道的限制：

- 模板修改系统在“解析 → 改写 → 写回”阶段仍可能产出损坏的 DOCX。
- 现阶段请只对文档副本使用模板工作区，并在交付前人工验收输出文件。

## 独立提示词生成器

仓库根目录保留了一个独立工具：

```powershell
python prompt_generator.py
```

它不会接入主程序后端，也不会修改已有会话或文档，只负责收集格式要求并生成一段可直接复制的中文提示词。

## 本地 API 概览

当前宿主层提供的主要接口包括：

- `GET /api/health`
- `GET/POST /api/sessions`
- `GET/PATCH/DELETE /api/sessions/{sessionId}`
- `POST /api/sessions/{sessionId}/attach-document`
- `POST /api/sessions/{sessionId}/messages`
- `POST /api/sessions/{sessionId}/messages/async`
- `GET /api/sessions/{sessionId}/message-jobs/{jobId}`
- `GET/PUT /api/model-config`
- `GET /api/templates/configs`
- `POST /api/templates/import-document`
- `POST /api/templates/runs`
- `GET /api/templates/runs/{jobId}`
- `POST /api/templates/open-output`

同步入口和异步入口的区别：

- `/messages` 会在 `sync_request_timeout_ms` 内等待结果
- `/messages/async` 会立即返回 job，再由调用方轮询
- 同步返回超时不等于后台任务失败

## 运行时目录

- `config.json`：模型配置
- `sessions/`：会话状态数据库
- `output/`：生成后的 DOCX
- `agent_workspace/`：运行时工作区
- `.tmp/`：临时目录
- `.tmp/web_uploads/`：Web 上传临时目录

## 常见问题

### 启动时报缺少 GUI 依赖

执行：

```powershell
pip install -e .
pip install -e ".[gui]"
```

### 启动器提示 `src/ts/dist` 不存在

说明构建产物缺失，重新执行：

```powershell
cd src/ts
npm install
npm run build
```

### 修改源码后，运行时仍是旧版本

只要改了 `src/langgraph-ts/`，就需要在 `src/ts` 重新构建。

### 同步请求超时，是不是已经失败了

不一定。

- `/messages` 只保证“这一跳最多等多久”
- 到达 `sync_request_timeout_ms` 后，返回的可能是 `E_SYNC_REQUEST_TIMEOUT`
- 这表示同步等待结束，不表示后台执行已经失败
- 是否真的失败，要以后续 job 状态为准

### 文档 observation 为什么有时不是同一路径

当前 observation 的设计是：

- 优先走 Python 工具链
- 允许在特定依赖缺失或解析失败场景下退到 TS 原生 fallback
- 两条路径都会输出同一份 schema，所以上层不需要区分两种 observation 类型

## 面向开发者

如果你要接手开发、排查主链或扩展能力，请优先阅读：

- [docs/项目详情.md](docs/项目详情.md)

建议先看这些入口：

- `src/langgraph-ts/runtime/graph.ts`
- `src/langgraph-ts/runtime/contracts.ts`
- `src/langgraph-ts/model/provider-adapter.ts`
- `src/langgraph-ts/projections/build-chat-projection.ts`
- `src/langgraph-ts/projections/build-template-projection.ts`
- `scripts/launch_gui.py`
- `src/python/gui/web_api.py`
- `src/python/api/ts_agent_bridge.py`
- `src/python/api/langgraph_format_bridge.py`
- `src/python/api/template_bridge.py`
- `src/python/webapp/gradio_app.py`
- `src/python/webapp/api_client.py`

历史归档不属于现役运行边界；排查当前行为时只从 `src/python/` 与 `src/langgraph-ts/` 进入。
