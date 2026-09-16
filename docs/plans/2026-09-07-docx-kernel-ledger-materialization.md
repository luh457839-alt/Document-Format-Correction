# DOCX 内核第三阶段：Ledger 物化闭环

## 目标

让 format `set_text` 真实通过 document-kernel 生成 artifact。graph 保留内存观察 bundle，但唯一写回事实改为 typed patch ledger；每次 transaction 使用唯一 artifact 路径，失败不产生 artifact。

## 固定决策

- `AgentState` 保存可 checkpoint 的 source handle、typed patch ledger 和 validation report。
- ledger 按顺序追加，按 patch key 去重；旧 checkpoint 缺少字段时按空 ledger 兼容。
- 物化从原始 source 读取并调用 `applyDocxTransaction`，成功后重新解析输出。
- 非 `set_text` 操作继续返回 `E_DOCX_UNSAFE_OPERATION`，不调用 legacy writer/materializer。

## 验收

覆盖单轮文本写入、同一 part 多 patch、checkpoint 重放去重、唯一 artifact、source 漂移拒绝、验证失败清理和旧 writer 静态守卫。下一阶段再规划格式 typed patch 与 template/session 迁移。
