# Review 问题与缺陷记录

本文档用于记录本项目 review 中发现的问题、缺陷、风险和处理状态。所有有效 review finding 都应追加记录；无阻塞问题时也应记录残余风险。

## 记录规则

- 每次 review 后追加记录。
- Findings 按严重程度记录，避免只写结论不写证据。
- 状态变化通过追加“状态更新”记录，不删除原始 finding。

## 严重程度

- `critical`：会导致数据损坏、安全问题、生产不可用或核心流程失败。
- `high`：重要功能错误、明显行为回归或验证缺失。
- `medium`：边界问题、可恢复错误、重要但不阻塞的质量问题。
- `low`：可维护性、诊断、文档或轻微一致性问题。
- `none`：未发现阻塞问题，仅记录残余风险。

## 状态

- `open`
- `accepted`
- `fixed`
- `deferred`
- `won't-fix`

## 记录模板

```markdown
### YYYY-MM-DD HH:mm - Review 标题

- Review 对象：
- 严重程度：critical | high | medium | low | none
- 问题：
- 证据：
- 影响：
- 建议：
- 状态：open | accepted | fixed | deferred | won't-fix
```

## Review 记录

### 2026-09-14 - 现有缺陷长线收口复核

- Review 对象：document-kernel 原始写回边界、RuntimeOutcome/diagnostics、三 CLI/Python bridge、启动与发布门禁。
- 严重度：none
- 发现：未发现阻塞当前离线发布门禁的问题。补齐 format/template bridge 的 canonical runtime payload 校验；事件持久化告警不再误判业务失败；kernel 继续对复杂结构、源漂移、非法 XML/关系和失败物化稳定拒绝且不提交 artifact。
- 证据：全量 Vitest `154 passed / 12 skipped`；Python unittest `128 passed`；真实 session/format/template bridge E2E `3 passed`；TS/frontend/OpenXML Release build 通过；8 份 `docs/*.docx` 经 OpenXML validator 全部 valid；active runtime static guard 通过；`git diff --check` 通过。启动器对缺失 `PyQt5.QtWebEngineWidgets` 返回明确 preflight 错误；LibreOffice 与真实 provider 未启用时保持受控 skipped/provider_unavailable。
- 影响：三 CLI 与 Python bridge 统一以 canonical outcome/diagnostics 为事实来源，同时保留旧 JSON 字段兼容；未恢复 `archive/legacy` 运行时路径，也未增加 CodeAct、SSE、脚本执行能力。
- 建议：发布环境具备真实 provider 时显式运行 smoke/regression；安装 LibreOffice 后启用 PDF 门禁；后续仅在独立运维设计中补充事件保留周期、删除审计和容量观测。
- 状态：accepted

### 2026-09-14 - RuntimeEvent 显式保留清理能力 Review

- 审查对象：`RuntimeEventLog` 事件时间索引、session CLI `prune_events` 命令与 Python bridge wrapper。
- 严重度：none
- 发现：未发现阻塞问题。清理必须由调用方显式提供 ISO-8601 cutoff；事件表对旧 schema 自动补齐 `occurred_at`，清理返回删除数量，且不影响 cutoff 当日及之后的事件。
- 证据：Vitest agent modernization/session CLI `15 passed`；Python runtime event bridge `6 passed`；TypeScript build、Python 全量 `126 passed`、Vitest 全量 `140 passed / 12 skipped`、前端 build、Open XML validator Release build 均通过。
- 建议：后续由运维流程确定保留周期并记录每次清理的 cutoff 与 deletedEvents；暂不启用自动后台清理。
- 状态：accepted

### 2026-09-08 12:45 - DOCX 基础设施闭环独立审查整改复核

- Review 对象：session 多轮语义、checkpoint 文档身份、ZIP/XML 严格校验、graph artifact 失败清理和发布验证器自举。
- 严重程度：high
- 问题：独立审查复现 3 个 high：session 后续轮次仍从初始源文件写入、同 thread 切换文档复用旧 bundle/handle、内置 kernel 放行重复 ZIP part 和可被 xmldom 容错修复的畸形 XML；另有 3 个 medium：后置解析/checkpoint 保存失败可能遗留 artifact、session 状态查询返回最早 turn、E2E 依赖预存 validator build 产物。
- 证据：新增测试首先得到 `4 failed, 35 passed`，分别命中四个主要行为缺口。修复后定向 Vitest `40/40 passed`，包括 session 两轮累积、最新 turn、跨文档状态清零、重复 central-directory part、严格 XML、checkpoint 保存失败 artifact 清理；实际 Python/Node/OpenXML E2E `3/3 passed`。E2E `setUpClass` 现在显式构建 Release validator，`.gitignore` 排除 validator `bin/obj`。
- 影响：session 的成功 artifact 成为下一轮权威输入；文档切换时清空 bundle/handle/ledger/pending/revision/artifact refs；JSZip 折叠前先校验原始 central directory；xmldom warning/error/fatal 均阻断；kernel 提交后的 reparse 或 checkpoint save 失败删除最终 artifact；无 turnRunId 查询返回最新记录。
- 建议：重新执行全量 Python、默认 Vitest、三项构建、8 份语料 Open XML 校验、静态扫描与 diff check；全部通过后才能将施工状态恢复为 `completed`。
- 状态：fixed

### 2026-09-08 03:25 - DOCX 基础设施闭环批次 0-6 最终复核

- Review 对象：`src/langgraph-ts/document-kernel` 物理模块、版本化 materialization checkpoint、session/template/format bridge、`src/python` 运行边界、Open XML 发布门禁。
- 严重程度：none
- 问题：未发现阻塞当前批次的缺陷。当前 kernel facade 仅公开 `inspectDocx`、`applyDocxTransaction`、`validateDocx`；现役源码与测试不再命中 `package_snapshot`、旧 writer、archive runtime import 或旧 CLI 路径。格式 transformer 已通过真实 format bridge 生成 DOCX，并由独立 validator 检查。
- 证据：Python 全量 `112 passed`；默认 Vitest `111 passed, 8 skipped`（真实模型显式门禁）；TypeScript 与前端 production build 通过；.NET 8 Release validator（`DocumentFormat.OpenXml 3.5.1`）构建通过，当前 `docs/*.docx` 为 `8/8 valid`、零错误；session/template/format 非 mock bridge E2E `3 passed`，每个成功 artifact 均经 Open XML 校验；kernel manifest 全集 untouched-part SHA-256 回归 `13 passed`；`git diff --check` 与 cached diff check 退出码均为 0。
- 影响：批次 0-6 已满足默认离线测试、clean-build CLI 路径、事务失败重试、artifact 清理和文档运行边界要求；没有启动后续 Agent Workflow 现代化。
- 建议：在具备凭据的发布环境设置 `DFC_RUN_REAL_MODEL_TESTS=1` 运行网络验收；安装 LibreOffice 的环境补跑 headless PDF 转换。
- 状态：fixed

### 2026-09-07 22:45 - 兼容物化入口 kernel 化复核

- Review 对象：`runtime/materialize.ts` 兼容入口。
- 严重程度：medium
- 问题：旧实现从 `package_snapshot` 重建整包 ZIP，存在丢失原始压缩/未知部件和覆盖输出的风险。
- 证据：入口现改为读取 bundle source path，并调用 kernel 的 `inspectDocx` 与 `applyDocxTransaction`；build 与 runtime/real-docx 回归通过。
- 影响：正式兼容入口不再执行整包 snapshot 重建，但 `relationship-reconcile`、`bundle-mutation` 和 parse bundle 仍保留历史 snapshot 读取。
- 建议：后续迁移这些读取路径并增加静态守卫，完成后关闭本 finding。
- 状态：fixed

### 2026-09-07 22:30 - Kernel 模块边界与 UTF-16 adapter 复核

- Review 对象：document-kernel 类型/reader/validator/patch/materializer 边界及 adapter XML 解码。
- 严重程度：medium
- 问题：本批次已建立独立模块入口，但核心实现仍暂在 `index.ts`，且 `package_snapshot` 和旧 relationship reconcile 读取路径仍存在。
- 证据：新增 `types.ts`、`errors.ts`、`package-reader.ts`、`inspection.ts`、`validator.ts`、`patch-engine.ts`、`materializer.ts`；adapter 改用 kernel 统一 XML 解码，并新增 UTF-16 fixture。30 项 kernel/adapter/write-tool 测试、25 项 runtime/real-docx 测试及 TS build 均通过。
- 影响：接口边界已可供后续迁移使用，但尚未达到“运行代码不依赖 snapshot/legacy materializer”的最终门禁。
- 建议：后续优先将 `index.ts` 内部实现物理迁入各模块，迁移 runtime/relationship-reconcile 到原始 ZIP overlay，再删除 snapshot 写入和旧 writer 引用。
- 状态：open

### 2026-09-09 - P0 运行契约 review 修复状态更新

- 审查对象：native SQLite checkpoint 跨轮 diagnostics/ToolMessage 边界、canonical outcome 优先级、template legacy status 投影与 Web API job 完成语义。
- 严重度：none
- 发现：此前 review 的 session 重试污染、template status 分叉及 Web API canonical failed 空 diagnostics 误完成风险均已修复；未发现新的阻塞实现问题。
- 证据：新增 session“前轮失败后重试成功”回归、template canonical failed status 投影回归、Web API canonical failed 且 diagnostics 为空回归。定向 `14 passed` 与 Python `2 passed`；TypeScript 全量 `140 passed / 12 skipped`；Python discover `115 passed`；frontend/.NET build 通过。
- 影响：session、format-runs、template 以本轮 canonical runtime outcome 作为完成判定来源，同时仍保留 diagnostics/runtimeDiagnostics/state.diagnostics 外部兼容字段；未恢复 `archive/legacy` runtime 依赖。
- 建议：保留远端 provider 延迟作为运行观测项，不再作为本轮发布阻断；其余本轮运行契约实现 finding 已关闭。
- 状态：fixed

### 2026-09-09 - P0 真实发布门禁复验

- 审查对象：P0 修复后的真实 DeepSeek smoke/regression 与 LibreOffice release gate。
- 严重度：none
- 证据：DeepSeek smoke/regression `11 passed`，此前超时的“repeated successful target resolution”已通过；LibreOffice release gate `7 passed`。TS 全量 `140 passed / 12 skipped`，Python discover `115 passed`，frontend/.NET build 通过。
- 结论：未发现新的发布阻断项；P0 已从 partial 更新为 completed。未修改 `config.json`，未恢复 `archive/legacy` runtime 依赖，未删除 diagnostics/runtimeDiagnostics/state.diagnostics 兼容字段。
- 状态：fixed

### 2026-09-07 22:05 - 复杂文本 block 定位与 artifact 回归复核

- Review 对象：`patch-compilation` 的段落文本目标解析、document-kernel `set_text` 物化及真实 DOCX artifact 生命周期。
- 严重程度：none
- 问题：真实页眉页脚段落常由多个纯文本 run 组成，旧编译路径将 block 直接交给 `set_text` 或误判为复杂结构，导致写工具失败且不产生 artifact；测试此前还固定读取请求输出路径，无法覆盖 kernel 生成的唯一 artifact 路径。
- 证据：新增 block→inline 定位测试；多 run 纯文本段落现验证所有 locator 均指向 `w:t` 后保留 paragraph patch，由内核更新首个 `w:t`、清空其余文本；含不可证明结构仍返回 `E_DOCX_COMPLEX_TEXT_REWRITE_UNSUPPORTED`。`real-docx-runtime.spec.ts` 八项回归全部通过（8/8），kernel/adapter/write-tool/runtime 合计 54 项通过，TS build 通过。
- 影响：当前批次的 body/table/header/footer、图片相邻文本、超链接和多节页眉页脚均可在不重建 ZIP/关系的前提下生成可重解析 artifact。
- 建议：继续拆分 reader/validator/materializer，并增加域、批注、修订、内容控件等复杂结构的显式拒绝 fixture；不要以 legacy writer 作为失败回退。
- 状态：fixed

### 2026-06-06 23:33 - 子代理架构审查：pending materialization 状态缺失

- Review 对象：LangGraph runtime materialize 门禁与 checkpoint 恢复语义。
- 严重程度：high
- 问题：materialize/reconcile 失败后，checkpoint 会保存已经 mutation 的 bundle，但 runtime 没有显式记录“待物化”状态；下一轮 `shouldMaterialize()` 只扫描当前 run 新增 diagnostics，可能无法重试物化历史已变更 bundle。
- 证据：`src/langgraph-ts/runtime/graph.ts:95` 记录 `initialDiagnosticCount`，`graph.ts:129`、`graph.ts:131`、`graph.ts:132` 将其传入 conditional edge；`graph.ts:616` 的 `shouldMaterialize()` 从当前 diagnostics 窗口扫描；`graph.ts:345` 的 `materializeNode()` 在 reconcile/materialize 失败时只返回 diagnostics；`graph.ts:167` 随后保存 state 到 checkpoint。该组合意味着“已变更但未成功 materialize”的事实只存在于历史 diagnostics 中，而历史 diagnostics 会被下一轮窗口排除。
- 影响：如果一轮写工具产生有效 mutation 后 materialize/reconcile 失败，用户下一轮要求重试输出但模型不再发新写工具，或相同写入被 idempotency 跳过，则 runtime 可能不会再次进入 materialize，导致 checkpoint 中的已变更 bundle 无法输出。
- 建议：不要让 diagnostics 承担控制状态。建议在 `AgentState` 增加显式物化状态，例如 `pending_materialization`、`mutation_revision` / `last_materialized_revision`；写工具实际改变 bundle 时置 pending，materialize 成功后清除，materialize/reconcile 失败后保留 pending。`shouldMaterialize()` 再结合当前 run blocking write error 与 pending 状态路由。
- 状态：open

### 2026-06-06 23:33 - 子代理架构审查：clean checkout 缺 legacy CLI 可复现路径

- Review 对象：普通 session/template compatibility runtime 的版本化与启动边界。
- 严重程度：high
- 问题：clean checkout 下普通会话和模板任务依赖的 legacy CLI 产物不可复现。
- 证据：`archive/legacy/python-host/python/api/ts_agent_bridge.py:31` 默认使用 `dist/runtime/cli.js`，`archive/legacy/python-host/python/api/template_bridge.py:45` 默认使用 `dist/templates/template-cli.js`；启动器只检查 session CLI 与 format CLI。`.gitignore` 忽略 `src/ts/dist/`；`git ls-files --stage src/ts/dist/runtime/cli.js src/ts/dist/templates/template-cli.js src/ts/dist/langgraph-ts/runtime/format-cli.js archive/legacy/ts-runtime` 无输出。`src/ts/package.json` 的 build 仅为 `tsc -p tsconfig.json`，`src/ts/tsconfig.json` 只 include `../langgraph-ts/**/*.ts`，因此能重建当前 LangGraph format CLI，但不能重建 legacy session/template CLI。
- 影响：新机器或 clean checkout 后，GUI 普通会话和模板任务可能依赖本机残留 dist 产物；缺失时只能在启动或运行模板任务时失败，且无法从版本库重建。
- 建议：二选一收口：要么把仍被现役路径依赖的 legacy TS runtime 源码纳入版本管理并提供明确 build 脚本；要么把 `src/ts/dist/runtime/cli.js` 与 `src/ts/dist/templates/template-cli.js` 作为 compatibility artifacts 明确纳入版本管理。同时建议把 template CLI 加入启动器 preflight。
- 状态：open

### 2026-06-06 23:33 - 子代理架构审查：diagnostics/error/result contract 分散

- Review 对象：TS runtime、format CLI、Python Web API、前端 API contract 的 diagnostics/error 翻译边界。
- 严重程度：medium
- 问题：diagnostics/error/result contract 仍分散在多层，Python/Web API 需要重复推断 runtime failure 语义。
- 证据：`src/langgraph-ts/runtime/contracts.ts` 中 runtime diagnostic 主要以开放字段承载；`src/langgraph-ts/runtime/format-cli.ts` 同时输出 `diagnostics`、`runtimeDiagnostics`、`state.diagnostics`；`archive/legacy/python-host/python/gui/web_api.py` 从多个位置聚合、去重并按 stage/error_code 推断失败；前端 `apiContracts.ts` 又维护独立错误/diagnostics shape。子代理还指出 `_dedupe_agent_diagnostics()` 只按 `stage/request_id/error_code/message/output_path` 去重，可能合并同 message 但不同 `diagnostic_kind`、`validation_stage` 或 part/target details 的诊断。
- 影响：新增 diagnostics stage 或 details 时，runtime、bridge、前端容易出现漏判、误判或丢失诊断细节。`E_PATCH_NO_EFFECT` 放行规则目前也按全量 diagnostics 判断，若未来复用到普通 session 的多轮状态，可能再次出现窗口语义不一致。
- 建议：定义共享 runtime diagnostic/error schema，至少统一 `stage`、`diagnostic_kind`、`severity/outcome`、`error_code`、`message`、`request_id`、`output_path`、`retryable`、`details`；由 TS runtime 输出标准 `runtimeOutcome` 或 `failureDiagnostics`，Python/前端只做投影。去重可改为完整规范化 JSON 相同才去重，或把 `diagnostic_kind/validation_stage/details` 纳入 key。
- 状态：open

### 2026-06-06 23:33 - 子代理架构审查：长期架构优化项

- Review 对象：启动器路径契约、现役 Python host 命名、前端轮询/job registry、测试/文档维护性、字体 fixture provenance。
- 严重程度：medium
- 问题：存在若干非阻塞但值得规划的架构优化点。
- 证据：`LANGGRAPH_TS_ROOT` 在 `scripts/launch_gui.py` 单独定义，各 bridge 各自硬编码 CLI 相对路径；`archive/legacy/python-host` 作为现役 compatibility host 虽已被文档说明，但路径命名仍容易被误解为纯归档；前端三类任务仍以轮询内存 job registry 为主，LangGraph runtime 使用 `graph.invoke()` 一次性返回状态，未暴露 stream/events；`tests/test_legacy_cleanup.py` 对 README、项目详情和 required host 文件做强硬编码；施工记录最新条目范围包含 `src/langgraph-ts/tooling/write-tool.ts`，但实际本轮未改该文件；真实字体 fixture 已接受入库但缺少来源/许可/provenance 说明。
- 影响：路径事实分散会增加后续迁移成本；长期维护中可能误删现役 host、遗漏 preflight、或让文档表达变化导致架构测试误报；二进制 fixture 后续审计缺少依据。
- 建议：将 `LANGGRAPH_TS_ROOT`、`TS_DIST_ROOT`、`SESSION_CLI_PATH`、`FORMAT_CLI_PATH`、`TEMPLATE_CLI_PATH`、`FRONTEND_INDEX_HTML` 收敛到 `project_paths.py`；为 `archive/legacy/python-host` 增加 active compatibility host README 或后续迁到中性路径；保留轮询 snapshot 兼容，同时规划 SSE/LangGraph events；文档测试只断言关键事实，不锁死表达；补字体 fixture 来源/许可说明。
- 状态：open

### 2026-06-06 23:23 - 合入前 diagnostics 审查状态更新

- Review 对象：2026-06-06 23:09 合入前并行审查发现与建议项。
- 严重程度：none
- 问题：状态更新。
- 证据：`src/langgraph-ts/tests/langgraph-runtime.spec.ts` 新增 checkpoint 历史非 no-op 错误后第二轮修正物化回归和 diagnostics stage/kind 断言；`src/langgraph-ts/tests/format-cli.spec.ts` 新增 `DFC_TEST_STATIC_MODEL=1` 负向门禁；`tests/test_workspace_web_api_contracts.py` 新增 reconcile 任意 error_code、output path 结构化错误和 diagnostics 去重回归；`tests/test_launch_gui.py` 覆盖缺 frontend dist；`tests/test_legacy_cleanup.py` 抽出 required host path 常量并覆盖根级 `node_modules/` ignore。验证中 Python 组合测试 46 项、format CLI 3 项、LangGraph runtime 17 项、真实 DOCX runtime 8 项、TS build、frontend build、diff 空白检查均通过。
- 影响：历史 write_tool 错误不再跨轮阻断用户修正后的物化；format-runs 能按 runtime failure stage 识别 reconcile/materialize 失败；output path 错误 payload 和 diagnostics 列表更稳定。
- 建议：后续若继续扩展 diagnostics stage，应同步补充阶段级 failure 规则和 Web API 契约测试；真实字体 fixture 体积仍按本轮用户选择保留。
- 状态：fixed

### 2026-06-06 23:09 - 合入前并行审查发现

- Review 对象：LangGraph format-runs runtime materialize 门禁、Web API diagnostics failure semantics、format job output path 错误结构、启动器/静态模型/诊断完整性测试边界。
- 严重程度：high
- 问题：历史非 no-op `write_tool` 错误会跨轮阻断后续修正后的物化；Web API 对 `reconcile` 阶段非标准错误码识别不完整。
- 证据：当前 `shouldMaterialize()` 从最新 diagnostics 向前扫描到 `materialize`，checkpoint 恢复后若上一轮未物化且留有非 no-op `write_tool.error_code`，下一轮即使用户修正并产生有效 mutation 仍会被历史错误阻断。`_extract_agent_diagnostic_failure()` 仅按固定 code 集识别 reconcile/materialize 失败，`stage="reconcile"` 且 `error_code="E_UNSUPPORTED_REFERENCE_KIND"` 一类运行时失败可能被可读 output path 掩盖。
- 影响：用户修正上一轮错误后仍拿不到输出 DOCX；format-runs 可能把运行时调和失败误标为 completed。
- 建议：将 materialize 判断窗口限定为当前 run 新增 diagnostics；Web API 按 `stage in {"reconcile", "materialize", "materialize_validation"}` 且存在 `error_code` 判 failed，同时保留 no-op 与有效 mutation 的既有规则。
- 状态：open
- 追加：真实 DOCX 回归仍有 8 项失败，原因是旧测试期待固定 output path 或非文本格式成功；需要单独迁移测试契约后再关闭。

### 2026-06-06 23:09 - 合入前建议项

- Review 对象：runtime diagnostics 完整性、format job 错误 payload、启动器 preflight、format CLI 测试模型门禁、测试维护性与仓库忽略规则。
- 严重程度：medium
- 问题：部分 write-tool detail diagnostics 缺少统一 `stage`/`diagnostic_kind`；Web API 会聚合重复 diagnostics；format job output path 缺失或不可读时错误 payload 不稳定；启动器缺少前端 dist 负向测试；format CLI `test_model_steps` 缺少未启用测试环境变量时的负向断言；legacy host required path 清单重复；根级 `node_modules/` 未显式忽略。
- 证据：`executeWriteDocumentCall()` 直接展开 `execution.diagnostics`；`_extract_agent_diagnostics()` 依次拼接 `response.diagnostics`、`runtimeDiagnostics`、`state.diagnostics`；格式任务 output path 异常通过裸 `RuntimeError` 进入通用错误分支；现有 tests 未覆盖缺 `src/frontend/dist/index.html` 与 `test_model_steps` 在未设置 `DFC_TEST_STATIC_MODEL=1` 时不得启用静态模型。
- 影响：错误详情可读性和前端展示一致性下降，重复 diagnostics 放大 payload，clean checkout/测试专用模型边界存在回归风险。
- 建议：补齐 diagnostics stage/kind、稳定去重、结构化 `E_OUTPUT_NOT_FOUND` payload、启动器和 format CLI 负向测试；将 required host path 抽为共享常量并补根级 `node_modules/` ignore。真实字体 fixture 本轮按用户选择保留入库，后续仓库体积敏感时再替换小夹具或 LFS。
- 状态：accepted

### 2026-09-11 - DOCX 保真 set_text 与确定性发布门禁 Review

- 审查对象：document-kernel reader/validator/patch/materializer 闭环、真实 DOCX boundary、OpenXML/LibreOffice gate、active runtime 静态引用扫描。
- 严重度：none
- 发现：未发现阻塞问题。精确文本写回、源/目标漂移、复杂结构拒绝、未修改 part hash 保持和失败清理均有测试；active runtime 不引用旧 writer、旧 CLI 或归档运行时。
- 证据：TypeScript 定向门禁 28 passed / 1 skipped；Python bridge/legacy 18 passed；TypeScript build、前端 build、OpenXML validator Release build 通过；LibreOffice 不可用时显式 skipped；git diff --check 无空白错误。
- 残余风险：真实 provider 网络验收仍受外部 endpoint/限流影响；LibreOffice 安装门禁依赖本机可用性；格式 typed patch 保持后续范围。
- 状态：accepted

### 2026-06-06 22:55 - 合入前审查项状态更新

- Review 对象：format-runs diagnostics failure semantics、compatibility host 版本化边界、启动器 preflight 和文档/backlog 收口。
- 严重程度：none
- 问题：状态更新。
- 证据：`src/langgraph-ts/tests/langgraph-runtime.spec.ts` 新增 mixed invalid write 回归，验证有效 mutation 后出现 `E_INVALID_OPERATION_PAYLOAD` 不产出 `output_docx_path`；`tests/test_workspace_web_api_contracts.py` 新增 Web API mixed invalid 回归，验证 format job failed 且无 `outputPath`；`tests/test_launch_gui.py` 新增缺 `dist/langgraph-ts/runtime/format-cli.js` 的 preflight 失败测试；`tests/test_legacy_cleanup.py` 新增 required compatibility host files 的 `git ls-files --error-unmatch` 校验，且 required list 覆盖 `python_tool_runner.py`、`context_regex.py`、`universal_docx_parser.py`、`model_worker.py`。`README.md` 不再把旧 frontend / 旧 TS runtime 作为建议阅读入口，`docs/项目详情.md` 已迁入下一步优化路线。
- 影响：format-runs 不再被可读 output path 掩盖非 no-op 写工具错误；clean checkout 边界可由测试识别；启动器能区分缺 session CLI 与缺 format CLI。
- 建议：提交前继续保留 required Python host、runtime fixtures、`outputs/.gitkeep` 和 format CLI/test 的暂存状态；若后续要压缩仓库体积，优先替换真实字体夹具而不是删除回归测试。
- 状态：fixed

### 2026-06-06 21:07 - 全代码审查：DOCX 物化修复与测试资产归位

- Review 对象：当前工作区 DOCX runtime 物化修复、Web API 诊断消费、真实 XML 回归夹具迁移与新增测试。
- 严重程度：high
- 问题：Web API 对 `E_PATCH_NO_EFFECT` / 物化失败的识别目前只被 mock 契约测试覆盖，真实 `submit_agent_turn` 默认 bridge 路径并不会把 `src/langgraph-ts` runtime diagnostics 返回给 Web API，因此 no-op 或 materialize validation failure 在真实前端工作流中仍可能只按“有 outputDocxPath 且文件可读”被标记为成功。
- 证据：`archive/legacy/python-host/python/api/ts_agent_bridge.py` 默认启动 `src/ts/dist/runtime/cli.js`；`src/ts/tsconfig.json` 只编译 `../langgraph-ts/**/*.ts` 到 `dist/langgraph-ts/**`，不生成/替换 `dist/runtime/cli.js`；`archive/legacy/ts-runtime/src/runtime/session-service.ts` 的 `submitUserTurn()` 返回 `response` 仅包含 `mode`、`goal`、`content`、`outputDocxPath`，没有 `diagnostics` 或 `runtimeDiagnostics`；新增 Python 测试通过 patch `src.python.gui.web_api.submit_agent_turn` 直接构造 diagnostics，未覆盖真实 bridge 输出。
- 影响：本次 runtime 层 no-op 检测和物化验收在 TS 单元/真实 DOCX 测试中有效，但 Web API “completed 不只依赖文件可读”的目标还没有端到端落地，用户仍可能在真实前端路径看到误成功。
- 建议：让真实 CLI/session-service 返回当前轮 diagnostics（或将 Web API bridge 切到 `runDocumentAgentGraph` 对应入口），并新增一个不 mock `submit_agent_turn` 的端到端/集成测试，验证真实 bridge 返回 `E_PATCH_NO_EFFECT` 时 formatting job failed。
- 状态：open

### 2026-06-06 21:27 - Review 状态更新

- Review 对象：2026-06-06 21:07 全代码审查 high finding。
- 严重程度：none
- 问题：状态更新。
- 证据：新增 `src/langgraph-ts/runtime/format-cli.ts` 与 `archive/legacy/python-host/python/api/langgraph_format_bridge.py`，`FormattingJobRegistry._run_job()` 已改为调用 `run_langgraph_format()`；新增 `test_workspace_format_run_uses_real_langgraph_format_bridge_diagnostics` 通过真实 Node format CLI 返回 `E_PATCH_NO_EFFECT` diagnostics，并验证 format-runs 状态为 `failed` 且无 `outputPath`；`submit_agent_turn` 在该测试中被保护为不可调用。
- 影响：真实 Web API 格式化链路已能消费当前 LangGraph runtime diagnostics，不再依赖 legacy session bridge 的无 diagnostics 响应判断任务完成。
- 建议：普通聊天 session bridge 迁移另行规划；保留本次 format-runs 专用 CLI/bridge 回归测试。
- 状态：fixed

### 2026-06-06 20:51 - DOCX 修改物化与测试资产归位 Review

- Review 对象：DOCX runtime no-op 物化门禁、Web API 诊断消费、`docs/runtime-regression/` 测试资产归位。
- 严重程度：high
- 问题：同一轮工具调用中，如果先有 `mutation_changed=true` 的有效修改，后续再出现 `E_PATCH_NO_EFFECT` no-op，原 `shouldMaterialize()` 只看最后一条 `write_tool` 诊断会阻断整轮物化；Web API 也会因为任意 `E_PATCH_NO_EFFECT` 诊断将已有有效修改的任务标记 failed。
- 证据：新增红灯测试 `langgraph-runtime.spec.ts` 的 “materializes changed writes when a later write in the same turn is a no-op” 复现 output_docx_path 为 `undefined`；新增 Python 契约测试 `test_workspace_format_run_allows_no_effect_diagnostic_when_other_mutations_changed` 复现 job status 为 `failed`。
- 影响：批量格式化中部分字段已真实修改、部分字段本来无需变化时，用户可能拿不到已物化输出，或 Web API 错误显示任务失败。
- 建议：按“自上次 materialize 后是否存在任意 `mutation_changed=true`”判断是否物化；Web API 仅在没有任何有效 mutation 时把 `E_PATCH_NO_EFFECT` 视为任务失败。
- 状态：fixed

### 2026-06-06 20:51 - 测试资产目录归位 Review

- Review 对象：`docs/runtime-regression/fixtures/` 与 `docs/runtime-regression/outputs/` 目录策略。
- 严重程度：none
- 问题：未发现阻塞问题。
- 证据：`docs/runtime-regression/fixtures/word-xml-format/**` 作为测试用例可被 `git status --untracked-files=all` 发现；`.gitignore` 忽略 `docs/runtime-regression/outputs/*` 并例外放行 `.gitkeep`；`git check-ignore -v` 确认 `outputs/runtime-media` 被忽略，`.gitkeep` 被例外放行；真实 DOCX runtime 测试已改为复制输入到 `outputs/` 临时目录运行并 cleanup。
- 影响：测试用例与测试产出分区明确；运行产物不再散落到 `docs/.runtime-media/`。
- 建议：提交时纳入 `fixtures/` 和 `outputs/.gitkeep`，继续排除 `outputs/` 下运行产物。
- 状态：open

### 2026-06-06 19:22 - DOCX 修改物化失效 Review

- Review 对象：LangGraph TS DOCX runtime 写入、物化、Web API workspace 完成状态判断。
- 严重程度：high
- 问题：runtime 将 `write_document` 工具 `executed=true` 误判为 DOCX XML 已实际修改，导致 no-op 写入仍可能物化并让 Web API 标记 completed；同时当前 XML 写入缺少 `w:bCs` 粗体配对、首行缩进互斥属性清理和 Word schema 子节点顺序保障。
- 证据：新增红灯测试中，`bundle-mutation.spec.ts` 复现 `w:bCs` 缺失、`w:hanging` 未清理、`rPr/pPr` 顺序错误；`langgraph-runtime.spec.ts` 复现 `mutation_changed=false` 仍产生 output DOCX；`test_workspace_web_api_contracts.py` 复现 runtime 返回 `E_PATCH_NO_EFFECT` 诊断但 workspace job 仍 completed。
- 影响：用户看到“处理完成”和可下载文件，但目标格式属性可能未实际落入 `word/document.xml`、`word/styles.xml` 或 `word/numbering.xml`，属于核心 DOCX 修改链路误报。
- 建议：以本次修复为基线保留回归测试；后续新增格式属性时同步补充 XML 物化不变量和输出重解析验收。
- 状态：fixed

### 2026-06-06 施工工作流 Skill 初始化 Review

- Review 对象：项目级施工/review 留档流程。
- 严重程度：none
- 问题：未发现阻塞问题。
- 证据：流程已明确施工记录、review 记录和 handoff 读取要求。
- 影响：无。
- 建议：后续可根据实际使用情况补充 `AGENTS.md`，提高 repo-local Skill 的自动发现概率。
- 状态：open

### 2026-06-06 18:24 - 工程文件命名与历史文档清理 Review

- Review 对象：前端/测试/文档重命名与历史文档删除结果。
- 严重程度：medium
- 问题：重命名后的目标文件仍未被 Git 跟踪，提交前存在只提交删除旧文件、遗漏新增文件的风险。
- 证据：`git status --short -- src/frontend tests/test_workspace_web_api_contracts.py tests/test_frontend_workspace_contracts.py docs/工作区API与模板契约.md docs/前端工作台设计方案.md docs/施工目标与变更记录.md docs/review问题与缺陷记录.md` 显示上述目标路径均为 `??`；`git ls-files -- ...` 对这些路径无输出。
- 影响：当前工作区验证可通过，但若后续提交未显式纳入这些未跟踪文件，会导致前端入口、重命名后的契约测试、迁移后的契约/设计文档和审计记录在版本库中缺失。
- 建议：提交前明确版本管理策略；若接受本次重命名结果，应将上述新路径加入 Git，并确认 `src/frontend/node_modules/` 与构建产物仍保持忽略。
- 状态：open

### 2026-06-06 18:27 - Review 状态更新

- Review 对象：工程文件命名与历史文档清理 Review。
- 严重程度：none
- 问题：状态更新。
- 证据：已执行 `git add -A` 暂存非忽略变更；`git diff --cached --name-only` 未命中 `node_modules`、`dist` 或 tsbuildinfo；`src/node_modules/` 已加入 `.gitignore`。
- 影响：重命名后的前端、测试、文档和审计记录会随本次提交进入版本库。
- 建议：保持依赖目录和构建产物忽略；后续提交前继续检查 staged 清单。
- 状态：fixed
### 2026-09-07 - document-kernel P0/P1 facade review

- 审查对象：`src/langgraph-ts/document-kernel/index.ts` 及 `document-kernel.spec.ts`
- 严重度：medium
- 发现：facade 已阻止危险路径、数字签名、原地覆盖和输出覆盖，并使用临时文件验证后提交；但本轮只接受空事务，尚未实现 typed XML patch，也未接入 format/template/session。
- 证据：kernel 5 tests、real-docx boundary 5 tests、TS build 均通过；实现中对非空 `patchSets` 返回 `E_DOCX_UNSAFE_OPERATION`。
- 建议：后续以 source hash + node fingerprint 引入最小 `w:t` typed patch，再逐步迁移 format 链路；保持验证失败不返回 artifact。
- 状态：accepted
### 2026-09-07 - typed text patch 与 format gate review

- 审查对象：`document-kernel` typed patch、format adapter、graph 非文本操作门禁。
- 严重度：medium
- 发现：typed `w:t` patch 已具备 source hash/fingerprint 漂移保护和未修改部件验证；但 graph 当前只对非文本操作做拒绝，文本操作尚未完整切换到 kernel transaction 的最终物化节点。
- 证据：`document-kernel`、adapter、`langgraph-runtime` 定向测试共 `26 passed`；施工记录明确标记 `partial`，adapter 尚未被 materialize node 消费。
- 建议：下一步增加 typed patch ledger 到 graph state/checkpoint，materialize 节点直接调用 `applyDocxTransaction`，成功后重新 `parseDocumentBundle`；完成前不得宣称 format 链路已完全统一。
- 状态：open
### 2026-09-07 - Ledger 物化闭环 review

- 审查对象：graph typed patch ledger、kernel materialize、checkpoint 兼容和唯一 artifact。
- 严重度：medium
- 发现：format 文本写入已从原始 source + ledger 通过 kernel 物化，旧 bundle materializer/reconcile 不再由 graph 调用；旧 checkpoint 缺少 ledger/handle 时可兼容恢复并重新 inspect source。
- 证据：kernel/adapter/runtime 定向测试 `26 passed`，runtime `17 passed`，TS build 通过；artifact 路径包含 `.dfc-artifacts` 和 transaction id。
- 建议：后续为 ledger 增加持久化 patch ledger 独立文件/manifest，并在 Open XML SDK 验证器接入后增加发布门禁；复杂格式操作继续保持显式拒绝。
- 状态：accepted
### 2026-09-07 - Kernel 编码与关系验证增量 review

- 审查对象：`document-kernel` XML 解码/回编码、Content Types 与 relationship validator。
- 严重度：medium
- 发现：补齐 UTF-16LE/BE BOM 与声明的 patch 路径，并增加重复 relationship ID、Content Type override、关系目标和不支持编码的失败门禁；当前实现仍集中在单文件 facade，尚未拆出 package reader/validator/materializer 模块。
- 证据：`document-kernel.spec.ts` 11 tests passed；`npm run build` 通过；UTF-16 输出保留 BOM/字节序并成功更新文本。
- 建议：下一批抽取稳定类型与 reader/validator 模块，补充关键 `r:id` 引用、Default content types、加密包和输出失败清理测试；复杂格式操作继续显式拒绝。
- 状态：open
### 2026-09-07 - Session/template CLI 边界增量 review

- 审查对象：`src/langgraph-ts/runtime/session-cli.ts`、`template-cli.ts` 及对应 bridge 契约。
- 严重度：medium
- 发现：补齐缺失的 CLI 模块和稳定 JSON 错误/CRUD 契约，测试与 TS build 通过；session 当前使用轻量 JSON 状态文件以恢复 bridge shape，尚未接入 LangGraph 原生 checkpointer 或统一事件流。
- 证据：session/template 定向测试 `4 passed`；kernel/runtime 回归 `32 passed`；`npm run build` 通过。
- 建议：批次 7 开始前将 session 状态迁移到现有 `SqliteCheckpointer`，并为 template 执行器接入 `runDocumentAgentGraph`，保留现有外部 JSON shape。
- 状态：open
### 2026-09-07 - 常用格式 typed transformer 增量 review

- 审查对象：`document-kernel` format transformer、kernel adapter、patch compiler、graph materialize。
- 严重度：high
- 发现：字体、字号、颜色、强调、段落缩进/间距、页面布局、style、numbering、settings 已不再走通用属性写回，真实 XML fixture 的核心格式用例可物化；但旧 runtime 中部分复杂目标仍返回无 artifact，且真实回归测试仍有旧输出路径/无 mutation 断言。
- 证据：kernel 12 passed、adapter 2 passed、runtime 17 passed；real-docx 5 passed、3 failed；失败包含 artifact path undefined、复杂目标没有有效 mutation 和语义目标边界。
- 建议：下一批先统一 `shouldMaterialize` 与 typed operation 的 mutation 语义，复杂结构明确返回稳定 `E_DOCX_COMPLEX_TEXT_REWRITE_UNSUPPORTED`，所有真实测试只使用 kernel 返回的 artifact path；完成前不得推进 SDK 发布门禁。
- 状态：open
- ### 2026-09-08 - DOCX 内核物理拆分与旧 snapshot 写回路径迁移 Review

  - 审查对象：document-kernel 模块边界、graph artifact 写回路径及真实 DOCX 回归断言。
  - 严重度：none
  - 发现：未发现阻塞问题。reader/validator/patch-engine/materializer 已提供独立导入边界；graph 物化使用原始 source + typed ledger 的 kernel transaction；真实回归使用 kernel 返回的唯一 artifact 路径。
  - 证据：定向测试 20 passed，TypeScript build 通过；`bundle-mutation` 仅作为 observation 兼容测试使用，未被 graph materialize 调用。
  - 建议：后续可将 facade 内部实现继续拆分，接入 Open XML SDK 发布门禁。
  - 状态：accepted

### 2026-09-09 - 本地模型验收与 LibreOffice 发布门禁 Review

- 审查对象：本地 OpenAI-compatible 模型配置/preflight、真实模型测试生命周期、provider 失败分类和 LibreOffice headless artifact 转换门禁。
- 严重度：medium
- 发现：未发现实现阻塞问题。loopback 服务可健康复用；本次启动的 llama-server 仅清理自身 PID；配置 preflight 不输出 API key；LibreOffice 不可用时明确 skipped。真实远端 endpoint 当前不可达，已按 `provider_unavailable` 受控跳过，未被本地模型结果替代。
- 证据：模型工厂/provider/lifecycle/LibreOffice 定向测试 `32 passed / 1 skipped`；默认 Vitest `138 passed / 9 skipped`；本地 smoke `6 passed`、regression `5 passed`；远端 preflight 记录 `provider endpoint .../v1/models unavailable: fetch failed`；Python discover `112 passed`；Open XML 定向 `4 passed`；TS、前端和 .NET 构建通过。
- 影响：本地量化模型能产生部分 `write_document` 调用，但仍出现 schema 目标/参数不兼容和上下文超限，不能作为远端发布验收证据；LibreOffice PDF 物理渲染门禁需安装后才能从 skipped 变为 passed。
- 建议：保留本地 `MODEL_TOOL_CALL_INCOMPATIBLE` 分类和远端严格 artifact 门禁；远端 endpoint 恢复及 LibreOffice 安装后重新执行显式发布套件。
- 状态：open

### 2026-09-09 - DeepSeek 真实验收契约闭环 Review

- 审查对象：provider document target 归一化、真实 DeepSeek smoke/regression 成功门禁、远端模型超时边界与 LibreOffice 发布转换。
- 严重度：none
- 发现：未发现阻塞问题。成功断言已与当前 document-kernel 路径一致，不再虚构成功 `reconcile` 阶段；`doc` shorthand 可映射到 document-wide patch target；远端 preflight、artifact、`write_tool`、materialize validation 和 PDF 转换均有真实通过结果。
- 证据：DeepSeek smoke `6 passed`、regression `5 passed`；LibreOffice `7 passed`；默认 Vitest `137 passed / 12 skipped`；Python `112 passed`；OpenXML 定向 `4 passed`；TypeScript、前端与 .NET validator build 通过。
- 残余风险：外部模型延迟/服务状态可能变化，测试会在 400 秒上限内归类为 `provider_unavailable`；远端凭据仍仅从用户配置读取，未进入仓库或诊断输出。
- 状态：accepted

### 2026-09-09 - P0 发布安全收口与运行契约统一 Review

- 审查对象：`RuntimeOutcome` canonical 投影、三类 CLI/Python bridge diagnostics 兼容、session no-op 失败语义及发布门禁验证。
- 严重度：high
- 发现：本轮 DeepSeek 真实 smoke/regression 未完整通过；重复目标解析用例在单次测试 `400000ms` 上限内超时，导致真实模型发布门禁仍不完整。
- 证据：`npm --prefix src/ts test -- --run ../langgraph-ts/tests/real-model-smoke.spec.ts ../langgraph-ts/tests/real-model-regression.spec.ts` 新鲜结果为 `10 passed / 1 failed`；失败用例为 `accepts repeated successful target resolution for 标准正文样本`，错误为 `Test timed out in 400000ms`。同套件其余 smoke/regression 用例通过，LibreOffice `7 passed`。
- 影响：不能将本轮 DeepSeek 真实验收标记为 completed；远端 provider 重复请求可能出现长时间无响应，发布时无法证明重复目标解析稳定性。
- 建议：保持当前 `provider_unavailable`/超时诊断和严格 artifact/materialize 门禁；待 DeepSeek endpoint/限流状态稳定后单独重跑该用例及完整 smoke/regression，取得新鲜全绿结果后再将施工记录更新为 completed。
- 状态：superseded（已由 2026-09-09 P0 真实发布门禁复验关闭）

### 2026-09-10 - Agent 架构现代化基础能力 Review

- 审查对象：版本化 RuntimeEvent、文件记忆 Store、SQLite event log。
- 严重度：none
- 发现：未发现阻塞问题。记忆默认关闭并限制 namespace/path；JSON 与 Markdown 双写；事件按 `(thread_id, run_id, seq)` 幂等并支持 replay；未触及 document-kernel 或 legacy runtime fallback。
- 证据：新增 `agent-modernization.spec.ts` 3 项通过；TypeScript build 通过；契约和文档已同步更新。
- 建议：后续将 `RuntimeEvent` 适配接入 `streamEvents`，并在 Python/前端消费前复用生成的 JSON Schema；保持首期不引入 SSE 与向量检索。
- 状态：accepted

### 2026-09-10 - Runtime 事件/记忆跨层收口 Review

- 审查对象：session CLI replay/memory CRUD、Python bridge/config、前端 canonical payload 校验。
- 严重度：none
- 发现：未发现阻塞问题。replay 事件库默认使用 state DB 的独立相邻文件，避免 checkpoint 写入锁竞争；memory 需显式配置启用；Python 与前端均只在 payload 存在 canonical 字段时校验，从而保持旧响应兼容。审查中发现 package-level Python API 未导出新 bridge 方法，已在同轮补齐。
- 证据：TS 定向 `11 passed`、全量 Vitest 通过（真实模型 11 项按配置 skipped）；Python discover `120 passed`；前端 build 与 OpenXML validator 通过；`git diff --check` 退出码 0。
- 残余风险：format/template 尚无独立 event replay，graph 仍使用 invoke lifecycle 适配而未启用 `streamEvents` v3。
- 状态：accepted

### 2026-09-11 - 三 CLI RuntimeEvent 统一与 streamEvents 适配 Review

- 审查对象：session、format、template 的 RuntimeEvent v1 事件落库/replay、streamEvents v3 回退、Python bridge 与前端 replay 契约。
- 严重度：none
- 发现：未发现阻塞问题。事件库使用独立 SQLite 并保持幂等追加；事件持久化失败不会改变业务结果；三类 CLI 保留旧投影并提供统一 `events`/`runtimeEvents`；全局默认路径与 `DFC_RUNTIME_EVENT_DB` 已由 Python 配置注入。
- 证据：定向 Vitest 22 passed；Python unittest discover 125 passed；TypeScript 与前端 build 通过；OpenXML validator 通过；git diff --check 仅报告已有行尾转换提示。
- 残余风险：真实 provider smoke/regression 不属于本次跨层契约门禁，仍需按 provider 可用性单独复验；事件库当前不自动清理。
- 状态：accepted

### 2026-09-14 - Gradio Web 前端迁移 Review

- 审查对象：`src/python/webapp/`、Gradio 启动器、React/Qt 现役入口清理。
- 严重度：medium
- 发现：Gradio Blocks 与 API client 已接入 canonical runtimeOutcome/artifact 门禁；template API 当前没有独立下载路由，客户端仅能使用已有 URL 或本地 artifact 路径。
- 证据：Webapp API client 3 项、runtime bridge E2E 5 项、启动/legacy/chat 相关 13 项 Python 测试通过；Gradio Blocks 创建和本地端口 smoke 通过。
- 建议：后续为 template job 增加受保护的下载路由，并补充浏览器级回归；当前不影响本地受控运行。
- 状态：accepted

### 2026-12-30 00:05 课程报告审查系统原型

- 对象 course_review/agent.py、workflow.py、writer.py、package.py 与开发集评测。
- 严重度 high，状态 fixed。指纹失败但错误明细为空时，旧条件会交付候选文档。已核查门禁标志并用 test_retries_with_bad_fingerprint_even_without_details 验证 3 次后拒绝输出。明确格式条件优先采用本地解析，审计保留模型建议，避免模型漏项直接覆盖规则。混合文字字体改为逐槽核查。
- 严重度 medium，状态 open。开发集完整模型组仍有无编号短标题漏判和列表误改。公开集 16/362 非标题段落误改，合成集 22/35 标题达标。证据见 course_review/notes/实验报告.md，后续需补充独立标注集与不同模型对照。部分多级编号仍按原文保留。XSD 不覆盖全部扩展部件，源表格错序会阻止交付。
- 接入记录 DeepSeek 官方推理 HTTP 402，已核实密钥文件适配器错误处理。开发集采用本地推理，未验证官方推理成功路径。

### 2026-12-30 00:47 线上与独立集验收

- 对象 course_review。严重度 high，状态 fixed。首轮线上模型返回无法解析的角色响应，已关闭 DeepSeek 思考并提高输出上限。重跑 4 条规范、8 个角色、端到端、Web 下载后复查、25 次开发集回归均成功。模型请求失败拦截交付，批量评测遇到诊断前的错误后终止，保留原始证据。
- 严重度 medium，状态 fixed。补充包关系、编号定义和关联部件检查及手工纠正重审。12 个样本两次修复逐字节一致。详见 course_review/notes/writer.md。
- 严重度 medium，状态 open。兼容性与模型外推仍有限制，源文档本身存在 XSD 错序时保留原件并拒绝输出。独立复核表尚待填写，角色与语义准确率不使用开发集成绩推定。

### 2026-12-30 01:15 并行复核与实验重算

- 严重度 medium，状态 fixed。Office 锁文件触发 BadZipFile 及清单异常。校验、评测与往返脚本已统一跳过临时所有者文件，普通额外文档仍遭拒绝。参见 test_holdout.py。
- 严重度 medium，状态 open。助手暂评完整组有 10 个标题差异，5 个集中在同一无编号短标题。证据为 course_review/experiments/assistant-review/evidence.jsonl。待人工独立复核后按锚点核验和重算，再确定调整方向。

### 2026-12-30 03:14 模板执行及语义修复

- 严重度 high，状态 fixed。写回和预期 XML 复用了部分对象逻辑，同一故障可能同时污染两侧。增加基于原件的独立段落文字、批准编号差量以及对象和域校验。注入故障测试与缓存篡改测试通过。
- 严重度 high，状态 fixed。重复使用同一复核标识可能重放旧选择。恢复采用原始证据摘要校验和分支检查点；非法编号、错误父级及不匹配输入均拒绝，重提不重复付费。见 test_incremental.py。
- 严重度 medium，状态 fixed。列表字体优先级、公式误报及 LibreOffice 题注分页已修复，浏览器三轮和双引擎渲染复验通过。
- 严重度 medium，状态 open。无编号受扰标题仍有漏判或层级不准。新版回归 10 个未达标标题，包含 1 个待确认。复杂浮动对象、嵌套表格内部、整段域、自定义制表位等仍保守处理。记录见 course_review/notes/模板闭环验收.md。

### 2026-12-30 04:43 审计与撤销复核

- 严重度 high，状态 fixed。补号此前可能在依赖的相邻新标题未批准时生效；人工调整后原编号也可能残留。新增同级证据依赖，按角色重算，旧审批失效。test_audit.py 回归通过。
- 严重度 high，状态 fixed。已保存的在线判断曾依赖当前密钥才能恢复；失败后重试可能重复执行。使用版本内的模型身份恢复检查点，已入库的重复请求先比对输入摘要。断开模型重启及恢复 V0 和 V8 均逐字节一致。
- 严重度 medium，状态 accepted。小模型独立探针第三条中止，模糊段落中有 2 处误判。标记为辅助测试，默认 APIZN。现有审计聚焦支持的属性，特殊对象按种类和字段成组，文档样式带来的颜色、边框和分页效果未覆盖全部继承情况。本地 SQLite 完整性校验依赖主机权限，版本库和 LangGraph 检查点分别提交。

### 2026-12-30 06:59 单文档工作台、静态稿与原生对照

- 严重度 high，状态 fixed。手动版本恢复曾可能继承原自动审查检查点，导致后续复审以旧原件为输入。版本存储和 Web 服务按手动模式清除续审标识、核验父版本摘要，并用手动稿输出新建任务。test_workspace.py 覆盖恢复、复查、模板移除、重试绑定与并发冲突。
- 严重度 high，状态 fixed。选区拆分或对象写入曾可能误改原生高亮及表格属性。保存后按选区和对象独立读回，失败整批拒绝。test_manual.py 注入原生高亮丢失、内容变化与对象写回失败，Edge 注入 409 后能保留草稿并成功重试。
- 严重度 medium，状态 fixed。窄屏工具栏状态变化导致点击位置偏移，依赖项受限遮蔽了待审批标记。固定窄屏布局及标记优先级，复测 360、390、1440 像素视口。单文档示例验证 7 个绿色、1 个黄色和 8 个红色内容块。Word 的表格单元格段落、列宽与编号公式已补充结构化显示。
- 严重度 medium，状态 open。APIZN 列表可用，实际推理调用被 HTTP 403 拒绝，错误包含余额相关字段。待服务商账户额度或访问权限恢复后复测线上专项与完整审查。test_online.py 确认错误脱敏，已在浏览器验证切换至本机规则可用。
- 严重度 medium，状态 accepted。结构化预览存在字体替代、复杂对象和分页精度边界。需逐页核实时可使用 Word 打印预览。跟踪副本已验证稳定轮询、真实 Word 保存和显式载入，原生授权弹窗与文件替换后句柄有效性依赖浏览器。当前审查互斥限于单进程。证据与使用条件见 course_review/notes/单文档工作台验收.md。

### 2026-12-30 07:23 模型设置与端到端复核

- 严重度 medium，状态 fixed。06:59 记录的线上调用受阻问题经更换用户提供的凭据和可用模型解除。旧模型在新配置下返回 HTTP 404，当前 APIZN 列表中可选择 gpt-5.6-luna。已通过网页模型测试、完整审查、续审与专项审查。服务端读取文件，站点与密钥路径绑定，浏览器偏好只记录模型、开关和模式。凭据轮换后可先获取模型列表再运行固定样例。
- 严重度 medium，状态 fixed。只看已配置标志及模型列表无法核实结构化推理结果。采用 Adviser 的原始结构化预测和固定答案核对，模拟错误输出时即使确定性解析可成功，探针仍会报告不符。test_online.py 覆盖缺文件、列表过滤、站点变更、请求重用和离线启动。
- 严重度 medium，状态 accepted。独立线上推理对“讨论与限制”返回一次证据不足和三次二级标题。原判定与人工决定分开审计。测试建议以同一份判断证据比较审批策略，独立请求之间的操作数量差异还包含模型波动。原始记录见 course_review/experiments/mode-check/online.json。

### 2026-12-30 07:40 页面站点切换复核

- 严重度 medium，状态 fixed。原模型选择仅面向服务端启动站点，新站点需要重启服务。增加独立站点配置、草稿探测、并发编辑冲突检测与地址变更后密钥隔离。test_sites.py 和本机双端点逐请求核对站点与合成凭据，验证改址时需重新填写对应密钥、同站点改名可沿用原密钥、并发修改只提交一份。历史续审复用已保存身份，真实 APIZN 站点删除后审批仍可运行。
- 严重度 low，状态 accepted。自定义站点使用 OpenAI 兼容接口的模型列表及结构化调用。具体模型能力由站点决定，建议先执行页面测试。当前 Windows 使用 DPAPI 保护导入密钥，其他系统在服务重启后需要重新填写。真实联调仅覆盖 APIZN。记录见 course_review/notes/开发实录.md 与 experiments/mode-check/sites.json。
