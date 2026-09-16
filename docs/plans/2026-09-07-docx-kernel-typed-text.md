# DOCX 内核第二阶段：精确文本 Patch 与 format 渐进接入

## 目标

在现有 document-kernel facade 上实现唯一安全写回路径：只允许对精确定位的 `w:t` 节点执行 typed `set_text`，并让 format 链路通过 adapter 使用该 facade。未迁移的格式操作显式拒绝，不回退到旧 writer。

## 接口与约束

- patch 必须携带 `partPath`、`xmlPath`、`sourcePartSha256`、`nodeFingerprint` 和新文本。
- source hash 或节点 fingerprint 漂移时拒绝。
- 未修改部件解压后 SHA-256 必须保持不变。
- 输出先写临时文件，验证通过后原子 rename；失败不得留下 artifact。
- 非文本 patch、关系/Content Types 修改、段落整体替换返回 `E_DOCX_UNSAFE_OPERATION`。

## 实施顺序

1. 新增 typed patch、fingerprint、保真和失败清理测试。
2. 实现 kernel overlay patch 和 authoritative re-inspection。
3. 新增 format adapter，仅转换精确文本操作。
4. 将 format runtime 的非文本操作切换为显式拒绝，禁止 legacy fallback。
5. 运行 kernel、real-docx、LangGraph、Python bridge 和静态引用检查。

## 验收与后续

本阶段验收后，下一阶段单独规划受限格式 typed patch；template/session 和 Agent workflow 不在本阶段范围内。
