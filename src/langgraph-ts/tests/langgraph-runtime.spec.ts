import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import JSZip from "jszip";
import type { AIMessage, BaseMessage, ToolMessage } from "@langchain/core/messages";
import { writePhaseOneFixtureDocx } from "./test-fixtures.js";
import { createRealDocxFixture, getRealDocxSample } from "./real-docx-fixtures.js";
import { parseDocumentBundle } from "../document-core/parse-document-bundle.js";
import type { ParsedDocumentBundle } from "../contracts/document-contracts.js";
import type { WriteToolInput } from "../tooling/contracts.js";
import { runDocumentAgentGraph } from "../runtime/graph.js";
import type {
  RuntimeCheckpointer,
  RuntimeModelAdapter,
  ProjectionIntent,
  RuntimeInput,
  TemplateTaskPayload
} from "../runtime/contracts.js";
import { createSemanticProjectionBundle } from "./semantic-fixtures.js";

const tempDirs: string[] = [];

async function makeTempDir(): Promise<string> {
  const dir = await mkdtemp(path.join(os.tmpdir(), "langgraph-runtime-"));
  tempDirs.push(dir);
  return dir;
}

beforeEach(() => {
  tempDirs.length = 0;
});

afterEach(async () => {
  await Promise.all(tempDirs.splice(0).map((dir) => rm(dir, { recursive: true, force: true })));
});

describe("phase 3 runtime graph", () => {
  it("routes template payloads into template mode and applies the same write tool path", async () => {
    const fixture = await createFixture();
    const model = new StaticModelAdapter([]);
    const templateTask: TemplateTaskPayload = {
      template_id: "gov-notice",
      instructions: "将正文第一段替换为模板文本",
      tool_input: {
        request_id: "tpl-write-1",
        operation: "set_text",
        target: {
          kind: "patch_targets",
          patch_target_ids: [fixture.firstInlineTargetId],
          patch_part_paths: [fixture.firstInlinePartPath]
        },
        payload: { value: "模板链路写入结果" }
      },
      semantic_tags: ["government_notice", "body_replace"]
    };

    const result = await runDocumentAgentGraph({
      thread_id: "template-thread",
      document_path: fixture.docxPath,
      user_message: "应用固定模板",
      template_task: templateTask
    }, {
      model,
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.state.mode).toBe("template");
    expect(result.state.semantic_tags.length).toBeGreaterThan(0);
    expect(result.state.semantic_tags).not.toEqual(["government_notice", "body_replace"]);
    expect(result.state.diagnostics.some((entry) => entry.stage === "template_classifier")).toBe(true);
    expect(result.state.executed_patch_keys).toHaveLength(1);
    expect(result.state.docx_patch_ledger).toHaveLength(1);
    expect(result.state.docx_source_handle?.sourceSha256).toMatch(/^[a-f0-9]{64}$/);
    expect(result.state.docx_validation_report?.valid).toBe(true);
    expect(result.state.checkpoint_schema_version).toBe(3);
    expect(result.state.pending_materialization).toBe(false);
    expect(result.state.mutation_revision).toBe(1);
    expect(result.state.last_materialized_revision).toBe(1);
    expect(result.state.document_bundle.document_ast.inlineNodes.find((node) => node.id === fixture.firstRunId)?.text).toBe("模板链路写入结果");
    expect(result.artifacts.output_docx_path).toBeTruthy();
    expect(result.reply).toContain("模板");
  });

  it("routes write requests into chat mode, updates bundle truth, and materializes a docx", async () => {
    const fixture = await createFixture();
    const model = new StaticModelAdapter([
      {
        type: "ai",
        text: "调用写工具修改正文。",
        toolCalls: [
          {
            id: "tool-call-1",
            name: "write_document",
            args: {
              request_id: "chat-write-1",
              operation: "set_text",
              target: {
                kind: "patch_targets",
                patch_target_ids: [fixture.firstInlineTargetId],
                patch_part_paths: [fixture.firstInlinePartPath]
              },
              payload: { value: "聊天链路写入结果" }
            } satisfies WriteToolInput
          }
        ]
      },
      {
        type: "ai",
        text: "已完成文档修改。"
      }
    ]);

    const result = await runDocumentAgentGraph({
      thread_id: "chat-thread",
      document_path: fixture.docxPath,
      user_message: "把第一段正文改成聊天链路写入结果"
    }, {
      model,
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.state.mode).toBe("chat");
    expect(result.state.executed_patch_keys).toHaveLength(1);
    expect(result.state.diagnostics.some((entry) => entry.stage === "write_tool")).toBe(true);
    expect(result.state.diagnostics.every((entry) => typeof entry.stage === "string" && entry.stage.length > 0)).toBe(true);
    expect(result.state.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          stage: "write_tool",
          diagnostic_kind: "write_tool_detail",
          request_id: "chat-write-1",
          operation: "set_text"
        })
      ])
    );
    expect(result.state.document_bundle.document_ast.inlineNodes.find((node) => node.id === fixture.firstRunId)?.text).toBe("聊天链路写入结果");
    expect(result.artifacts.output_docx_path).toBeTruthy();
    expect(result.artifacts.output_docx_path).toContain(".dfc-artifacts");
    const outputBuffer = await readFile(result.artifacts.output_docx_path);
    expect(outputBuffer.byteLength).toBeGreaterThan(0);
    expect(result.reply).toContain("已完成");
  });

  it("does not materialize when an executed write produces no XML mutation", async () => {
    const fixture = await createFixture();
    const model = new StaticModelAdapter([
      {
        type: "ai",
        text: "调用写工具写入相同正文。",
        toolCalls: [
          {
            id: "tool-call-noop",
            name: "write_document",
            args: {
              request_id: "chat-noop-1",
              operation: "set_text",
              target: {
                kind: "patch_targets",
                patch_target_ids: [fixture.firstInlineTargetId],
                patch_part_paths: [fixture.firstInlinePartPath]
              },
              payload: { value: fixture.firstText }
            } satisfies WriteToolInput
          }
        ]
      },
      {
        type: "ai",
        text: "未产生实际改动。"
      }
    ]);

    const result = await runDocumentAgentGraph({
      thread_id: "chat-noop-thread",
      document_path: fixture.docxPath,
      user_message: "把第一段正文改成它当前相同的文本"
    }, {
      model,
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.artifacts.output_docx_path).toBeUndefined();
    expect(result.state.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          stage: "write_tool",
          request_id: "chat-noop-1",
          executed: true,
          mutation_changed: false,
          error_code: "E_PATCH_NO_EFFECT"
        })
      ])
    );
    expect(result.state.diagnostics.some((entry) => entry.stage === "materialize")).toBe(false);
  });

  it("materializes changed writes when a later write in the same turn is a no-op", async () => {
    const fixture = await createFixture();
    const outputPath = path.join(fixture.dir, "mixed-noop.docx");
    const model = new StaticModelAdapter([
      {
        type: "ai",
        text: "先修改正文，再重复写入同一正文。",
        toolCalls: [
          {
            id: "tool-call-change",
            name: "write_document",
            args: {
              request_id: "chat-mixed-change",
              operation: "set_text",
              target: {
                kind: "patch_targets",
                patch_target_ids: [fixture.firstInlineTargetId],
                patch_part_paths: [fixture.firstInlinePartPath]
              },
              payload: { value: "混合写入有效修改" }
            } satisfies WriteToolInput
          },
          {
            id: "tool-call-noop-after-change",
            name: "write_document",
            args: {
              request_id: "chat-mixed-noop",
              operation: "set_text",
              target: {
                kind: "patch_targets",
                patch_target_ids: [fixture.firstInlineTargetId],
                patch_part_paths: [fixture.firstInlinePartPath]
              },
              payload: { value: "混合写入有效修改" }
            } satisfies WriteToolInput
          }
        ]
      },
      {
        type: "ai",
        text: "混合写入已完成。"
      }
    ]);

    const result = await runDocumentAgentGraph({
      thread_id: "chat-mixed-noop-thread",
      document_path: fixture.docxPath,
      output_path: outputPath,
      user_message: "先修改，再重复写入相同文本"
    }, {
      model,
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.artifacts.output_docx_path).toContain(path.join(".dfc-artifacts", "mixed-noop."));
    expect(result.state.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ request_id: "chat-mixed-change", mutation_changed: true }),
        expect.objectContaining({ request_id: "chat-mixed-noop", mutation_changed: false, error_code: "E_PATCH_NO_EFFECT" }),
        expect.objectContaining({ stage: "materialize" })
      ])
    );
  });

  it("does not materialize changed writes when a later write reports a non-no-op tool error", async () => {
    const fixture = await createFixture();
    const outputPath = path.join(fixture.dir, "mixed-invalid.docx");
    const model = new StaticModelAdapter([
      {
        type: "ai",
        text: "先修改正文，再发出无效写入。",
        toolCalls: [
          {
            id: "tool-call-change-before-invalid",
            name: "write_document",
            args: {
              request_id: "chat-invalid-change",
              operation: "set_text",
              target: {
                kind: "patch_targets",
                patch_target_ids: [fixture.firstInlineTargetId],
                patch_part_paths: [fixture.firstInlinePartPath]
              },
              payload: { value: "无效写入前的有效修改" }
            } satisfies WriteToolInput
          },
          {
            id: "tool-call-invalid-after-change",
            name: "write_document",
            args: {
              request_id: "chat-invalid-payload",
              operation: "set_font",
              target: {
                kind: "patch_targets",
                patch_target_ids: [fixture.firstInlineTargetId],
                patch_part_paths: [fixture.firstInlinePartPath]
              },
              payload: {}
            } satisfies WriteToolInput
          }
        ]
      },
      {
        type: "ai",
        text: "检测到工具错误，未输出文档。"
      }
    ]);

    const result = await runDocumentAgentGraph({
      thread_id: "chat-mixed-invalid-thread",
      document_path: fixture.docxPath,
      output_path: outputPath,
      user_message: "先修改，再触发无效写入"
    }, {
      model,
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.artifacts.output_docx_path).toBeUndefined();
    expect(result.state.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ request_id: "chat-invalid-change", mutation_changed: true }),
        expect.objectContaining({
          stage: "write_tool",
          request_id: "chat-invalid-payload",
          error_code: "E_INVALID_OPERATION_PAYLOAD"
        })
      ])
    );
    expect(result.state.diagnostics.some((entry) => entry.stage === "materialize")).toBe(false);
  });

  it("ignores historical non-no-op write errors when a later checkpointed turn fixes the request", async () => {
    const fixture = await createFixture();
    const checkpoint = new InMemoryCheckpointer();
    const outputPath = path.join(fixture.dir, "checkpoint-fixed.docx");

    const firstRun = await runDocumentAgentGraph({
      thread_id: "checkpoint-fix-invalid-thread",
      document_path: fixture.docxPath,
      output_path: outputPath,
      user_message: "先修改，再触发错误"
    }, {
      model: new StaticModelAdapter([
        {
          type: "ai",
          text: "先修改正文，再发出无效写入。",
          toolCalls: [
            {
              id: "tool-call-change-before-fix",
              name: "write_document",
              args: {
                request_id: "checkpoint-invalid-change",
                operation: "set_text",
                target: {
                  kind: "patch_targets",
                  patch_target_ids: [fixture.firstInlineTargetId],
                  patch_part_paths: [fixture.firstInlinePartPath]
                },
                payload: { value: "第一次有效修改但不应输出" }
              } satisfies WriteToolInput
            },
            {
              id: "tool-call-invalid-before-fix",
              name: "write_document",
              args: {
                request_id: "checkpoint-invalid-payload",
                operation: "set_font",
                target: {
                  kind: "patch_targets",
                  patch_target_ids: [fixture.firstInlineTargetId],
                  patch_part_paths: [fixture.firstInlinePartPath]
                },
                payload: {}
              } satisfies WriteToolInput
            }
          ]
        },
        { type: "ai", text: "检测到工具错误，等待用户修正。" }
      ]),
      checkpoint
    });

    const secondRun = await runDocumentAgentGraph({
      thread_id: "checkpoint-fix-invalid-thread",
      document_path: fixture.docxPath,
      output_path: outputPath,
      user_message: "修正请求，重新写入有效内容"
    }, {
      model: new StaticModelAdapter([
        {
          type: "ai",
          text: "使用修正后的写入参数。",
          toolCalls: [
            {
              id: "tool-call-fixed-after-invalid",
              name: "write_document",
              args: {
                request_id: "checkpoint-fixed-change",
                operation: "set_text",
                target: {
                  kind: "patch_targets",
                  patch_target_ids: [fixture.firstInlineTargetId],
                  patch_part_paths: [fixture.firstInlinePartPath]
                },
                payload: { value: "第二轮修正后的有效修改" }
              } satisfies WriteToolInput
            }
          ]
        },
        { type: "ai", text: "修正后的修改已完成。" }
      ]),
      checkpoint
    });

    expect(firstRun.artifacts.output_docx_path).toBeUndefined();
    expect(firstRun.state.pending_materialization).toBe(true);
    expect(firstRun.state.mutation_revision).toBe(1);
    expect(firstRun.state.last_materialized_revision).toBe(0);
    expect(firstRun.state.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          stage: "write_tool",
          request_id: "checkpoint-invalid-payload",
          error_code: "E_INVALID_OPERATION_PAYLOAD"
        })
      ])
    );
    expect(secondRun.artifacts.output_docx_path).toContain(path.join(".dfc-artifacts", "checkpoint-fixed."));
    expect(secondRun.state.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          stage: "write_tool",
          request_id: "checkpoint-fixed-change",
          mutation_changed: true,
          kernel_ready: true
        }),
        expect.objectContaining({ stage: "materialize", output_path: expect.stringContaining(path.join(".dfc-artifacts", "checkpoint-fixed.")) })
      ])
    );
  });

  it("migrates a legacy checkpoint to versioned materialization defaults", async () => {
    const fixture = await createFixture();
    const checkpoint = new InMemoryCheckpointer();
    await checkpoint.save("legacy-checkpoint", {
      messages: [],
      semantic_tags: [],
      executed_patch_keys: [],
      diagnostics: [],
      artifact_refs: []
    });

    const result = await runDocumentAgentGraph({
      thread_id: "legacy-checkpoint",
      document_path: fixture.docxPath,
      user_message: "解释当前文档，不要修改"
    }, {
      model: new StaticModelAdapter([{ type: "ai", text: "未修改。" }]),
      checkpoint
    });

    expect(result.state.checkpoint_schema_version).toBe(3);
    expect(result.state.docx_patch_ledger).toEqual([]);
    expect(result.state.artifact_refs).toEqual([]);
    expect(result.state.pending_materialization).toBe(false);
    expect(result.state.mutation_revision).toBe(0);
    expect(result.state.last_materialized_revision).toBe(0);
  });

  it("retains pending work across source drift and retries without a new write after recovery", async () => {
    const fixture = await createFixture();
    const checkpointState = new Map<string, unknown>();
    const outputPath = path.join(fixture.dir, "retry-after-drift.docx");
    const originalBytes = await readFile(fixture.docxPath);
    const writeCall = {
      id: "retry-write",
      name: "write_document",
      args: {
        request_id: "retry-write",
        operation: "set_text",
        target: {
          kind: "patch_targets",
          patch_target_ids: [fixture.firstInlineTargetId],
          patch_part_paths: [fixture.firstInlinePartPath]
        },
        payload: { value: "恢复后完成物化" }
      } satisfies WriteToolInput
    };
    const invalidCall = {
      id: "retry-invalid",
      name: "write_document",
      args: {
        request_id: "retry-invalid",
        operation: "set_font",
        target: {
          kind: "patch_targets",
          patch_target_ids: [fixture.firstInlineTargetId],
          patch_part_paths: [fixture.firstInlinePartPath]
        },
        payload: {}
      } satisfies WriteToolInput
    };

    const firstRun = await runDocumentAgentGraph({
      thread_id: "retry-after-drift",
      document_path: fixture.docxPath,
      output_path: outputPath,
      user_message: "登记写入但暂不输出"
    }, {
      model: new StaticModelAdapter([
        { type: "ai", text: "登记写入。", toolCalls: [writeCall, invalidCall] },
        { type: "ai", text: "等待修复。" }
      ]),
      checkpoint: new InMemoryCheckpointer(checkpointState)
    });
    expect(firstRun.artifacts.output_docx_path).toBeUndefined();
    expect(firstRun.state.pending_materialization).toBe(true);

    await writeFile(fixture.docxPath, Buffer.concat([originalBytes, Buffer.from("source-drift")]));
    const driftRun = await runDocumentAgentGraph({
      thread_id: "retry-after-drift",
      document_path: fixture.docxPath,
      user_message: "重试输出"
    }, {
      model: new StaticModelAdapter([{ type: "ai", text: "重试。" }]),
      checkpoint: new InMemoryCheckpointer(checkpointState)
    });
    expect(driftRun.artifacts.output_docx_path).toBeUndefined();
    expect(driftRun.state.pending_materialization).toBe(true);
    expect(driftRun.state.last_materialized_revision).toBe(0);
    expect(driftRun.state.diagnostics).toEqual(expect.arrayContaining([
      expect.objectContaining({ stage: "materialize", error_code: "E_DOCX_SOURCE_CHANGED" })
    ]));

    await writeFile(fixture.docxPath, originalBytes);
    const recoveredRun = await runDocumentAgentGraph({
      thread_id: "retry-after-drift",
      document_path: fixture.docxPath,
      user_message: "源文件已恢复，再次输出"
    }, {
      model: new StaticModelAdapter([{ type: "ai", text: "继续物化。" }]),
      checkpoint: new InMemoryCheckpointer(checkpointState)
    });
    expect(recoveredRun.artifacts.output_docx_path).toBeTruthy();
    expect(recoveredRun.state.pending_materialization).toBe(false);
    expect(recoveredRun.state.mutation_revision).toBe(1);
    expect(recoveredRun.state.last_materialized_revision).toBe(1);
  });

  it("retains pending work after an output failure and retries without a new write", async () => {
    const fixture = await createFixture();
    const checkpoint = new InMemoryCheckpointer();
    const artifactDir = path.join(fixture.dir, ".dfc-artifacts");
    await writeFile(artifactDir, "blocks artifact directory creation");

    const failedRun = await runDocumentAgentGraph({
      thread_id: "retry-after-output-failure",
      document_path: fixture.docxPath,
      output_path: path.join(fixture.dir, "output-retry.docx"),
      user_message: "修改并输出"
    }, {
      model: new StaticModelAdapter([
        {
          type: "ai",
          text: "写入。",
          toolCalls: [{
            id: "output-retry-write",
            name: "write_document",
            args: {
              request_id: "output-retry-write",
              operation: "set_text",
              target: {
                kind: "patch_targets",
                patch_target_ids: [fixture.firstInlineTargetId],
                patch_part_paths: [fixture.firstInlinePartPath]
              },
              payload: { value: "输出故障恢复" }
            } satisfies WriteToolInput
          }]
        },
        { type: "ai", text: "尝试输出。" }
      ]),
      checkpoint
    });
    expect(failedRun.artifacts.output_docx_path).toBeUndefined();
    expect(failedRun.state.pending_materialization).toBe(true);
    expect(failedRun.state.diagnostics).toEqual(expect.arrayContaining([
      expect.objectContaining({ stage: "materialize", error_code: "E_DOCX_ATOMIC_COMMIT_FAILED" })
    ]));

    await rm(artifactDir, { force: true });
    const recoveredRun = await runDocumentAgentGraph({
      thread_id: "retry-after-output-failure",
      document_path: fixture.docxPath,
      user_message: "输出位置已恢复"
    }, {
      model: new StaticModelAdapter([{ type: "ai", text: "继续输出。" }]),
      checkpoint
    });
    expect(recoveredRun.artifacts.output_docx_path).toBeTruthy();
    expect(recoveredRun.state.pending_materialization).toBe(false);
    expect(recoveredRun.state.last_materialized_revision).toBe(1);
  });

  it("materializes typed font writes through document-kernel", async () => {
    const fixture = await createFixture();
    const model = new StaticModelAdapter([
      {
        type: "ai",
        text: "调用写工具修改字体。",
        toolCalls: [
          {
            id: "tool-call-style",
            name: "write_document",
            args: {
              request_id: "chat-style-1",
              operation: "set_font",
              target: {
                kind: "patch_targets",
                patch_target_ids: [fixture.firstInlineTargetId],
                patch_part_paths: [fixture.firstInlinePartPath]
              },
              payload: { font_name: "Arial" }
            } satisfies WriteToolInput
          }
        ]
      },
      {
        type: "ai",
        text: "字体已更新。"
      }
    ]);

    const result = await runDocumentAgentGraph({
      thread_id: "chat-style-thread",
      document_path: fixture.docxPath,
      user_message: "把第一段的字体改成 Arial"
    }, {
      model,
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.artifacts.output_docx_path).toBeDefined();
    expect(result.state.diagnostics).not.toEqual(expect.arrayContaining([expect.objectContaining({ error_code: "E_DOCX_UNSAFE_OPERATION" })]));
  });

  it("rejects template relationship writes before legacy materialization", async () => {
    const fixture = await createFixture();
    const model = new StaticModelAdapter([]);
    const templateTask: TemplateTaskPayload = {
      template_id: "gov-notice-settings",
      instructions: "为文档补齐 settings.xml",
      tool_input: {
        request_id: "tpl-settings-1",
        operation: "set_settings_flag",
        target: {
          kind: "patch_targets",
          patch_target_ids: ["target:settings:settings"],
          patch_part_paths: ["word/settings.xml"]
        },
        payload: { settings: { zoom: "bestFit" } }
      }
    };

    const result = await runDocumentAgentGraph({
      thread_id: "template-settings-thread",
      document_path: fixture.docxPath,
      user_message: "应用模板设置",
      template_task: templateTask
    }, {
      model,
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.artifacts.output_docx_path).toBeUndefined();
    expect(result.state.diagnostics).toEqual(expect.arrayContaining([expect.objectContaining({ error_code: "E_PATCH_TARGET_NOT_FOUND" })]));
  });

  it("routes explanation-only requests into clarify mode without materialize", async () => {
    const fixture = await createFixture();
    const model = new StaticModelAdapter([
      {
        type: "ai",
        text: "这是文档结构说明，不执行修改。"
      }
    ]);

    const result = await runDocumentAgentGraph({
      thread_id: "clarify-thread",
      document_path: fixture.docxPath,
      user_message: "解释一下这个文档的结构，不要修改"
    }, {
      model,
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.state.mode).toBe("clarify");
    expect(result.state.executed_patch_keys).toEqual([]);
    expect(result.artifacts.output_docx_path).toBeUndefined();
    expect(result.reply).toContain("说明");
  });

  it("returns structured semantic tool failures without polluting bundle truth", async () => {
    const fixture = await createFixture();
    const originalText = fixture.bundle.document_ast.inlineNodes.find((node) => node.id === fixture.firstRunId)?.text;
    const model = new StaticModelAdapter([
      {
        type: "ai",
        text: "尝试调用一个低置信语义选择器。",
        toolCalls: [
          {
            id: "tool-call-semantic",
            name: "write_document",
            args: {
              request_id: "chat-write-semantic",
              operation: "set_font",
              target: {
                kind: "semantic_selector",
                semantic: "title_like_paragraphs"
              },
              payload: {
                baseline_from_semantic: "body_like_paragraphs",
                sync_fields: ["font_name"]
              }
            } satisfies WriteToolInput
          }
        ]
      },
      {
        type: "ai",
        text: "工具失败，等待进一步指示。"
      }
    ]);

    const result = await runDocumentAgentGraph({
      thread_id: "chat-semantic-failure",
      document_path: fixture.docxPath,
      user_message: "把摘要段落字体改成 Arial"
    }, {
      model,
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.state.executed_patch_keys).toEqual([]);
    expect(result.state.document_bundle.document_ast.inlineNodes.find((node) => node.id === fixture.firstRunId)?.text).toBe(originalText);
    expect(
      result.state.diagnostics.some(
        (entry) =>
          entry.error_code === "E_SEMANTIC_TARGET_LOW_CONFIDENCE" ||
          entry.error_code === "E_SEMANTIC_TARGET_AMBIGUOUS" ||
          entry.error_code === "E_BODY_BASELINE_UNDERDETERMINED"
      )
    ).toBe(true);
    expect(result.artifacts.output_docx_path).toBeUndefined();
  });

  it("records semantic alignment audit diagnostics on successful title-to-body font sync", async () => {
    const fixture = await createFixture();
    const checkpoint = new InMemoryCheckpointer();
    await checkpoint.save("chat-semantic-success", {
      messages: [],
      mode: "chat",
      document_path: fixture.docxPath,
      output_path: fixture.docxPath.replace(/\.docx$/i, ".semantic-success.docx"),
      document_bundle: createSemanticProjectionBundle(),
      chat_projection: undefined,
      template_projection: undefined,
      template_config: undefined,
      semantic_tags: [],
      executed_patch_keys: [],
      diagnostics: [],
      artifact_refs: []
    });
    const model = new StaticModelAdapter([
      {
        type: "ai",
        text: "调用语义写工具把标题字体同步到正文。",
        toolCalls: [
          {
            id: "tool-call-semantic-success",
            name: "write_document",
            args: {
              request_id: "chat-write-semantic-success",
              operation: "set_font",
              target: {
                kind: "semantic_selector",
                semantic: "title_like_paragraphs"
              },
              payload: {
                baseline_from_semantic: "body_like_paragraphs",
                sync_fields: ["font_name", "font_size_pt", "is_bold", "is_italic"]
              }
            } satisfies WriteToolInput
          }
        ]
      },
      {
        type: "ai",
        text: "语义字体同步已完成。"
      }
    ]);

    const result = await runDocumentAgentGraph({
      thread_id: "chat-semantic-success",
      document_path: fixture.docxPath,
      user_message: "把标题字体同步为正文"
    }, {
      model,
      checkpoint
    });

    expect(result.artifacts.output_docx_path).toBeUndefined();
    expect(result.state.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ error_code: "E_DOCX_TARGET_DRIFT" })
      ])
    );
  });

  it("persists executed_patch_keys in checkpoint state and skips duplicate mutation on replay", async () => {
    const fixture = await createFixture();
    const checkpoint = new InMemoryCheckpointer();
    const repeatedToolCall = {
      id: "tool-call-dup",
      name: "write_document",
      args: {
        request_id: "chat-write-dup",
        operation: "set_text",
        target: {
          kind: "patch_targets",
          patch_target_ids: [fixture.firstInlineTargetId],
          patch_part_paths: [fixture.firstInlinePartPath]
        },
        payload: { value: "重复执行测试" }
      } satisfies WriteToolInput
    };

    const firstRun = await runDocumentAgentGraph({
      thread_id: "checkpoint-thread",
      document_path: fixture.docxPath,
      user_message: "第一次执行修改"
    }, {
      model: new StaticModelAdapter([
        { type: "ai", text: "第一次调用写工具。", toolCalls: [repeatedToolCall] },
        { type: "ai", text: "第一次执行完成。" }
      ]),
      checkpoint
    });

    const secondRun = await runDocumentAgentGraph({
      thread_id: "checkpoint-thread",
      document_path: fixture.docxPath,
      user_message: "恢复后继续同一修改"
    }, {
      model: new StaticModelAdapter([
        { type: "ai", text: "恢复后再次调用同一写工具。", toolCalls: [repeatedToolCall] },
        { type: "ai", text: "恢复执行结束。" }
      ]),
      checkpoint
    });

    expect(firstRun.state.executed_patch_keys).toHaveLength(1);
    expect(firstRun.artifacts.output_docx_path).toBeTruthy();
    expect(firstRun.state.mutation_revision).toBe(1);
    expect(firstRun.state.last_materialized_revision).toBe(1);
    expect(firstRun.state.diagnostics.filter((entry) => entry.stage === "materialize")).toHaveLength(1);
    expect(secondRun.state.executed_patch_keys).toHaveLength(1);
    expect(secondRun.state.mutation_revision).toBe(1);
    expect(secondRun.state.last_materialized_revision).toBe(1);
    expect(secondRun.state.pending_materialization).toBe(false);
    expect(secondRun.state.diagnostics.some((entry) => entry.skip_reason === "idempotency_hit")).toBe(true);
    expect(secondRun.state.diagnostics.filter((entry) => entry.stage === "materialize")).toHaveLength(1);
    expect(secondRun.artifacts.output_docx_path).toBeUndefined();
    expect(secondRun.state.document_bundle.document_ast.inlineNodes.find((node) => node.id === fixture.firstRunId)?.text).toBe("重复执行测试");
  });

  it("records provider adapter failures and does not materialize when provider compatibility breaks", async () => {
    const fixture = await createFixture();
    const result = await runDocumentAgentGraph({
      thread_id: "provider-adapter-failure",
      document_path: fixture.docxPath,
      user_message: "把第一段正文改掉"
    }, {
      model: {
        async invoke(): Promise<AIMessage> {
          const { AIMessage } = await import("@langchain/core/messages");
          return new AIMessage({
            content: "provider_tool_args_unmappable: unsupported provider args",
            additional_kwargs: {
              runtime_diagnostics: [
                {
                  stage: "provider_adapter",
                  provider: "deepseek",
                  provider_diagnostic_kind: "provider_tool_args_unmappable",
                  message: "unsupported provider args"
                }
              ]
            }
          });
        }
      },
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.artifacts.output_docx_path).toBeUndefined();
    expect(result.state.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          stage: "provider_adapter",
          provider: "deepseek",
          provider_diagnostic_kind: "provider_tool_args_unmappable"
        })
      ])
    );
    expect(result.state.diagnostics.some((entry) => entry.stage === "materialize")).toBe(false);
  });

  it("passes projection intent into projection builder and reasoning context", async () => {
    const fixture = await createFixture();
    const model = new CapturingModelAdapter([{ type: "ai", text: "已读取焦点投影。" }]);
    const projectionIntent: ProjectionIntent = {
      focus_regex_probe: "标题段",
      chat_text_budget: 320
    };

    const result = await runDocumentAgentGraph({
      thread_id: "projection-intent-thread",
      document_path: fixture.docxPath,
      user_message: "把第一段正文改成新的内容",
      projection_intent: projectionIntent
    }, {
      model,
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.state.chat_projection?.diagnostics.focusRegexProbe).toBe("标题段");
    expect(model.lastInvocationMessages.join("\n")).toContain("regex_hit");
    expect(model.lastInvocationMessages.join("\n")).toContain("标题段");
  });

  it("keeps runtime chat/template projection diagnostics aligned for the same projection intent", async () => {
    const fixture = await createFixture();
    const model = new StaticModelAdapter([{ type: "ai", text: "已读取投影上下文。" }]);
    const projectionIntent: ProjectionIntent = {
      focus_regex_probe: "标题段",
      chat_text_budget: 320,
      template_text_budget: 480,
      template_batch_budget: 220,
      chat_neighbor_window: 1,
      template_local_context_window: 1
    };

    const result = await runDocumentAgentGraph({
      thread_id: "projection-alignment-thread",
      document_path: fixture.docxPath,
      user_message: "解释当前投影",
      projection_intent: projectionIntent
    }, {
      model,
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.state.chat_projection?.diagnostics.textBudget).toBe(320);
    expect(result.state.template_projection?.diagnostics.textBudget).toBe(480);
    expect(result.state.chat_projection?.traceability.paragraphIds).toEqual(
      result.state.template_projection?.paragraphs.map((paragraph) => paragraph.paragraphId)
    );
    expect(result.state.template_projection?.diagnostics.batchCount).toBeGreaterThanOrEqual(1);
  });

  it("classifies template projections from real projection batches instead of trusting template_config semantic_tags", async () => {
    const fixture = await createFixture();
    const model = new StaticModelAdapter([]);
    const templateTask: TemplateTaskPayload = {
      template_id: "gov-notice-runtime",
      instructions: "按模板修改正文",
      tool_input: {
        request_id: "tpl-runtime-1",
        operation: "set_text",
        target: {
          kind: "patch_targets",
          patch_target_ids: [fixture.firstInlineTargetId],
          patch_part_paths: [fixture.firstInlinePartPath]
        },
        payload: { value: "分类后模板写入结果" }
      },
      semantic_tags: ["do_not_trust_config"]
    };

    const result = await runDocumentAgentGraph({
      thread_id: "template-classifier-runtime",
      document_path: fixture.docxPath,
      user_message: "应用模板",
      template_task: templateTask,
      projection_intent: {
        template_text_budget: 480,
        template_batch_budget: 220
      }
    }, {
      model,
      checkpoint: new InMemoryCheckpointer()
    });

    expect(result.state.semantic_tags).not.toEqual(["do_not_trust_config"]);
    expect(result.state.semantic_tags.length).toBeGreaterThan(0);
    expect(
      result.state.diagnostics.some(
        (entry) => entry.stage === "template_classifier" && Array.isArray(entry.semantic_tags) && entry.semantic_tags.length > 0
      )
    ).toBe(true);
    expect(result.state.document_bundle.document_ast.inlineNodes.find((node) => node.id === fixture.firstRunId)?.text).toBe(
      "分类后模板写入结果"
    );
  });

  it("resets document-specific checkpoint state when a thread switches documents", async () => {
    const first = await createFixture();
    const secondDir = await makeTempDir();
    const secondPath = path.join(secondDir, "second.docx");
    await writePhaseOneFixtureDocx(secondPath);
    const checkpoint = new InMemoryCheckpointer();
    await runDocumentAgentGraph({
      thread_id: "switch-document-thread",
      document_path: first.docxPath,
      user_message: "inspect first"
    }, { model: new StaticModelAdapter([{ type: "ai", text: "first" }]), checkpoint });

    const result = await runDocumentAgentGraph({
      thread_id: "switch-document-thread",
      document_path: secondPath,
      user_message: "inspect second"
    }, { model: new StaticModelAdapter([{ type: "ai", text: "second" }]), checkpoint });

    expect(result.state.document_path).toBe(secondPath);
    expect(result.state.document_bundle?.source.docxPath).toBe(secondPath);
    expect(result.state.docx_source_handle?.sourcePath).toBe(secondPath);
    expect(result.state.docx_patch_ledger).toEqual([]);
    expect(result.state.pending_materialization).toBe(false);
    expect(result.state.mutation_revision).toBe(0);
    expect(result.state.last_materialized_revision).toBe(0);
  });

  it("removes a committed artifact when checkpoint persistence fails", async () => {
    const fixture = await createFixture();
    const checkpoint: RuntimeCheckpointer = {
      load: async () => undefined,
      save: async () => { throw new Error("checkpoint unavailable"); }
    };
    const model = new StaticModelAdapter([
      {
        type: "ai",
        text: "execute",
        toolCalls: [{
          id: "checkpoint-failure-tool",
          name: "write_document",
          args: {
            request_id: "checkpoint-failure-write",
            operation: "set_text",
            target: { kind: "patch_targets", patch_target_ids: [fixture.firstInlineTargetId], patch_part_paths: [fixture.firstInlinePartPath] },
            payload: { value: "must be removed" }
          }
        }]
      },
      { type: "ai", text: "completed" }
    ]);
    await expect(runDocumentAgentGraph({
      thread_id: "checkpoint-save-failure",
      document_path: fixture.docxPath,
      output_path: path.join(fixture.dir, "checkpoint-failure.docx"),
      user_message: "write"
    }, { model, checkpoint })).rejects.toThrow("checkpoint unavailable");
    const artifactDir = path.join(fixture.dir, ".dfc-artifacts");
    await expect(readFile(path.join(artifactDir, "checkpoint-failure.docx"))).rejects.toThrow();
    const { readdir } = await import("node:fs/promises");
    const remaining = await readdir(artifactDir).catch(() => []);
    expect(remaining.filter((name) => name.endsWith(".docx"))).toEqual([]);
  });

});

class StaticModelAdapter implements RuntimeModelAdapter {
  private readonly steps: ModelStep[];
  private index = 0;

  constructor(steps: ModelStep[]) {
    this.steps = steps;
  }

  async invoke(messages: BaseMessage[], _input: RuntimeInput): Promise<AIMessage> {
    const step = this.steps[this.index] ?? { type: "ai", text: "默认回复。" };
    this.index += 1;
    const { AIMessage } = await import("@langchain/core/messages");
    if (step.type !== "ai") {
      throw new Error("Only AI steps are supported.");
    }
    return new AIMessage({
      content: step.text,
      tool_calls: step.toolCalls?.map((call) => ({
        id: call.id,
        name: call.name,
        args: call.args
      }))
    });
  }
}

class CapturingModelAdapter implements RuntimeModelAdapter {
  readonly lastInvocationMessages: string[] = [];
  private readonly steps: ModelStep[];
  private index = 0;

  constructor(steps: ModelStep[]) {
    this.steps = steps;
  }

  async invoke(messages: BaseMessage[], _input: RuntimeInput): Promise<AIMessage> {
    this.lastInvocationMessages.splice(0, this.lastInvocationMessages.length, ...messages.map((message) => JSON.stringify(message)));
    const step = this.steps[this.index] ?? { type: "ai", text: "默认回复。" };
    this.index += 1;
    const { AIMessage } = await import("@langchain/core/messages");
    return new AIMessage({
      content: step.text,
      tool_calls: step.toolCalls?.map((call) => ({
        id: call.id,
        name: call.name,
        args: call.args
      }))
    });
  }
}

class InMemoryCheckpointer implements RuntimeCheckpointer {
  constructor(private readonly state = new Map<string, unknown>()) {}

  async load(threadId: string): Promise<unknown | undefined> {
    return this.state.get(threadId);
  }

  async save(threadId: string, state: unknown): Promise<void> {
    this.state.set(threadId, structuredClone(state));
  }
}

type ModelStep =
  | {
      type: "ai";
      text: string;
      toolCalls?: Array<{
        id: string;
        name: string;
        args: WriteToolInput;
      }>;
    };

async function createFixture(): Promise<{
  dir: string;
  docxPath: string;
  bundle: ParsedDocumentBundle;
  firstInlineTargetId: string;
  firstInlinePartPath: string;
  firstRunId: string;
  firstText: string;
}> {
  const dir = await makeTempDir();
  const docxPath = path.join(dir, "sample.docx");
  await writePhaseOneFixtureDocx(docxPath);
  const bundle = await parseDocumentBundle({ docxPath, mediaDir: path.join(dir, "media") });
  const firstInline = bundle.document_ast.inlineNodes.find((node) => node.nodeType === "text" && node.id && node.text);
  if (!firstInline) {
    throw new Error("expected a writable inline text node");
  }
  return {
    dir,
    docxPath,
    bundle,
    firstInlineTargetId: `target:inline:${firstInline.id}`,
    firstInlinePartPath: firstInline.partPath,
    firstRunId: firstInline.id,
    firstText: firstInline.text
  };
}
