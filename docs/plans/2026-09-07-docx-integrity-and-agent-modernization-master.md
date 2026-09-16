# DOCX 保真内核与 Agent 架构现代化总实施计划

> **面向 AI 代理的工作者：** 该计划按批次执行。每个批次先补失败测试，再实现最小变更、运行专门门禁，并更新 `docs/施工目标与变更记录.md` 与 `docs/review问题与缺陷记录.md`。不得跳过失败测试或把未验收的批次整体合并。

**目标：** 建立唯一、事务化、可验证的 DOCX 保真写回内核，迁移 format、template、session 三条写入链路，并在内核稳定后以 LangGraph 原生持久化、事件流、workspace 和记忆机制完成 Agent Workflow 现代化。

**架构：** 原始 DOCX ZIP 是唯一事实来源，AST、投影和 relationship graph 只用于观察、定位和生成 typed patch。所有写入必须经过 `inspectDocx`、`applyDocxTransaction`、`validateDocx` facade；失败不得产出 artifact，也不得回退到 Python/legacy writer。Agent 层只提交 typed patch ledger，不直接读写 ZIP/XML。

**技术栈：** TypeScript、LangGraph JS、LangChain message/tool schema、JSZip（仅作保真 ZIP overlay）、`@xmldom/xmldom`（受限 XML patch）、Python bridge、.NET 8 `DocumentFormat.OpenXml 3.5.1` CI 验证器。

---

## 当前基线与恢复点

- 当前工作区包含用户已有 WIP，禁止 reset、checkout 或覆盖无关改动。
- document-kernel facade、typed `set_text`、patch ledger 和 format adapter 已存在，但仍是中间态。
- 当前基线：kernel/adapter/LangGraph 单测与 TS build 通过；真实 DOCX runtime 8 项失败；session/template CLI 源文件缺失；Python bridge 仍可装载 `scripts/write_docx_from_ir.py`。
- 每次新会话先读取本计划、施工记录最新条目、review 记录未关闭项和 `git status --short`，然后从第一个未完成批次继续。

## 第一项目：DOCX 完整性与调用统一

### 批次 0：WIP 隔离、失败样本和静态止血

**文件：** `docs/runtime-regression/fixtures/**`、`docs/runtime-regression/README.md`、`src/langgraph-ts/tooling/schema.ts`、`src/langgraph-ts/core/types.ts`、`src/langgraph-ts/tooling/payload-normalization.ts`、`src/python/api/python_tool_runner.py`、`tests/test_legacy_cleanup.py`。

- 固化脱敏失败 DOCX、输入指令、预期修改和 Word 报错；fixture 必须可脱离用户目录复现。
- 将危险通用操作从模型公开 schema 移除；旧 payload 只能返回 `E_DOCX_UNSAFE_OPERATION`，不能悄悄转发。
- Python writer 入口改为明确拒绝并透传结构化错误；禁止自动 fallback。
- 静态守卫扫描运行源码，阻止 `write_docx_from_ir`、`Document.save()`、`UniversalDocxParser` 写回和 `archive/legacy` runtime import。
- 门禁：静态测试、旧操作负向测试、fixture 可读性测试全部通过。

### 批次 1：保真 package reader 与 inspection

**文件：** `src/langgraph-ts/document-kernel/package-reader.ts`、`src/langgraph-ts/document-kernel/inspection.ts`、`src/langgraph-ts/document-kernel/errors.ts`、`src/langgraph-ts/document-kernel/index.ts`、`src/langgraph-ts/tests/document-kernel-package.spec.ts`。

- ZIP 加载启用 CRC 校验，拒绝重复路径、大小写冲突、路径穿越、加密包和缺失 `[Content_Types].xml`、`_rels/.rels`、`word/document.xml`。
- 保存每个 part 的原始压缩包来源、解压后 SHA-256、媒体 hash 和不透明部件清单；未触及部件不得序列化重写。
- XML 编码只接受 UTF-8、UTF-16LE、UTF-16BE BOM/声明；其他编码返回 `E_DOCX_XML_INVALID`。
- inspection 输出 `DocumentPackageHandle`、structure index、relationship graph、content type projection，不保存整包 `package_snapshot`。

### 批次 2：严格 validator 与安全 patch engine

**文件：** `src/langgraph-ts/document-kernel/validator.ts`、`src/langgraph-ts/document-kernel/patch-engine.ts`、`src/langgraph-ts/document-kernel/types.ts`、`src/langgraph-ts/tests/document-kernel-validation.spec.ts`、`src/langgraph-ts/tests/document-kernel-patch.spec.ts`。

- 固化错误码：`E_DOCX_SOURCE_CHANGED`、`E_DOCX_PACKAGE_INVALID`、`E_DOCX_XML_INVALID`、`E_DOCX_RELATIONSHIP_INVALID`、`E_DOCX_CONTENT_TYPE_INVALID`、`E_DOCX_SIGNATURE_UNSUPPORTED`、`E_DOCX_UNSAFE_OPERATION`、`E_DOCX_COMPLEX_TEXT_REWRITE_UNSUPPORTED`、`E_DOCX_IN_PLACE_WRITE_FORBIDDEN`、`E_DOCX_OUTPUT_EXISTS`、`E_DOCX_VALIDATION_FAILED`、`E_DOCX_ATOMIC_COMMIT_FAILED`。
- `set_text` 只允许精确 `w:t` 节点；target 必须带 part hash 与 node fingerprint。段落整体替换、关系/Content Types 修改、未知子节点重排一律拒绝。
- allowlist 只在专用变换器中增加 run/paragraph/section/style/numbering/settings 字段；普通格式 patch 不可触及 `.rels` 或 `[Content_Types].xml`。
- 复杂段落、图片、超链接、书签、域、公式、批注、修订、内容控件、页眉页脚、脚注尾注和多节 fixture 必须证明未修改部分字节/解压 hash 不变。

### 批次 3：事务物化和 authoritative re-inspection

**文件：** `src/langgraph-ts/document-kernel/materializer.ts`、`src/langgraph-ts/runtime/materialize.ts`、`src/langgraph-ts/runtime/graph.ts`、`src/langgraph-ts/tests/real-docx-runtime.spec.ts`、`src/langgraph-ts/tests/document-kernel-transaction.spec.ts`。

- 从原始 ZIP 读取，在 overlay 中只替换 changed parts；临时文件位于输出目录且名称唯一。
- 依次执行 ZIP/CRC、XML、relationship、Content Types、关键 `r:id` 和主文档结构验证，再重新 inspect 输出并核对修改效果及未触及 part hash。
- source/output 相同、output 已存在、source hash 漂移、验证失败、rename 失败均不产出最终 artifact；临时文件必须清理。
- 输出路径兼容旧 API shape，但成功路径必须是内核返回的实际路径，不覆盖调用方指定文件。

### 批次 4：format 链路收口

**文件：** `src/langgraph-ts/runtime/format-cli.ts`、`src/langgraph-ts/runtime/document-kernel-adapter.ts`、`src/python/api/langgraph_format_bridge.py`、format/runtime tests。

- format 只向 ledger 提交 typed patch；任何未迁移操作稳定返回 `E_DOCX_UNSAFE_OPERATION`。
- 修复真实 DOCX 回归中旧固定路径、旧段落整体重建和关系 reconcile 预期，改为验证内核 artifact 与 validation contract。
- Python bridge 只校验输入、启动 Node、读取 JSON 和透传错误，不判断 DOCX 是否“看起来可读”。

### 批次 5：template 与 session 迁移

**文件：** `src/langgraph-ts/runtime/template-cli.ts`、`src/langgraph-ts/runtime/session-cli.ts`、`src/python/api/template_bridge.py`、`src/python/api/ts_agent_bridge.py`、对应 tests、启动器和文档。

- 新 CLI 复用同一 `runDocumentAgentGraph` 与 document-kernel facade，保留现有外部 JSON shape。
- session 文档轮次调用统一 graph；普通聊天保持响应契约但不得写 DOCX。
- 移除当前运行入口对旧 `dist/runtime/cli.js`、`dist/templates/template-cli.js`、Python writer 和 `archive/legacy` 的依赖；历史目录可保留但静态守卫不得命中。

### 批次 6：独立 Open XML SDK / LibreOffice 验收

**文件：** `tools/openxml-validator/**`、`.github/workflows/**` 或现有 CI 配置、`docs/runtime-regression/README.md`、发布门禁 tests。

- 新增 .NET 8 工具，固定 `DocumentFormat.OpenXml 3.5.1`，用 `WordprocessingDocument.Open(..., false)` 与 `OpenXmlValidator` 输出 JSON。
- CI 对每个生成 artifact 要求零 validation error；LibreOffice 可用时增加 headless PDF 转换，否则明确标记 skipped。
- 发布门禁必须同时通过内核验证、SDK 验证、真实语料 diff、TypeScript/Python/frontend build 和静态引用扫描。

## 第二项目：Agent Workflow 现代化（仅在第一项目批次 0-6 全部通过后启动）

### 批次 7：LangGraph 原生 checkpointer

- 用已安装版本的 LangGraph `StateGraph.compile({ checkpointer })`、thread/run config 和 reducers 替代手写 `RuntimeCheckpointer.load/save`；保留兼容读取迁移器并增加 checkpoint schema version。
- 只保存 package handle、投影、typed patch ledger、validation report、artifact manifest 和可恢复摘要，不保存 `package_snapshot`。

### 批次 8：统一 runtime event schema 与 stream

- 定义版本化 `node/tool/validation/artifact/failure` 事件，使用 LangGraph `stream`/`streamEvents` 输出；Python Web API 变为事件投影层。
- 新增 SSE，保留轮询兼容接口但不维护第二套事实状态；事件与最终 checkpoint 使用同一 reducer 事实。

### 批次 9：workspace memory 与 artifact manifest

- 为每个 thread/run 创建隔离 workspace，保存 source handle、patch ledger、validation report、artifact manifest、诊断和摘要。
- 所有临时文件和媒体观察文件使用内容 hash 命名，执行清理和生命周期测试。

### 批次 10：受控 CodeAct 与 orchestration 收敛

- CodeAct sandbox 仅开放只读分析、定位、比较、验证；实际写入必须调用 typed document tool。
- 删除 provider adapter 内部重复 agent loop、Python 三套 job 状态机和重复重试；使用 LangChain tools/middleware 与 LangGraph conditional edges。
- 第二项目不得修改 `document-kernel` 内部；新能力只能增加版本化 typed operation 与 fixture。

## 全量验收命令

```powershell
python -m unittest discover -s tests -v
npm --prefix src/ts test -- --runInBand
npm --prefix src/ts run build
npm --prefix src/frontend run build
dotnet test tools/openxml-validator
git diff --check
rg -n "write_docx_from_ir|Document\.save\(|package_snapshot|archive/legacy|dist/runtime/cli\.js|dist/templates/template-cli\.js" src scripts tests
```

“完成”定义：所有必需测试通过、静态守卫无运行入口命中、SDK 验证零错误、失败路径无 artifact、施工记录和 review 记录包含实际命令与结果。任何未满足项都保持 `partial`，不得宣称完成。
