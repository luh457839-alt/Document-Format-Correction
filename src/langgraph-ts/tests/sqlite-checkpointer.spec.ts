import { afterEach, describe, expect, it } from "vitest";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { AIMessage, type BaseMessage } from "@langchain/core/messages";
import { MemorySaver } from "@langchain/langgraph";
import { SqliteCheckpointer } from "../runtime/sqlite-checkpointer.js";
import { runDocumentAgentGraph } from "../runtime/graph.js";
import type { RuntimeInput, RuntimeModelAdapter } from "../runtime/contracts.js";
import type { WriteToolInput } from "../tooling/contracts.js";
import { parseDocumentBundle } from "../document-core/parse-document-bundle.js";
import { writePhaseOneFixtureDocx } from "./test-fixtures.js";

const tempDirs: string[] = [];

async function makeTempDir(): Promise<string> {
  const dir = await mkdtemp(path.join(os.tmpdir(), "langgraph-runtime-sqlite-"));
  tempDirs.push(dir);
  return dir;
}

describe("phase 3 sqlite checkpointer", () => {
  afterEach(async () => {
    await Promise.all(tempDirs.splice(0).map((dir) => rm(dir, { recursive: true, force: true })));
  });

  it("round-trips agent state with message restoration and executed patch keys", async () => {
    const dir = await makeTempDir();
    const sqlitePath = path.join(dir, "phase3-checkpoint.db");
    const checkpointer = new SqliteCheckpointer(sqlitePath);

    await checkpointer.save("thread-1", {
      messages: [
        new AIMessage({
          content: "checkpoint reply"
        })
      ] as never,
      mode: "chat",
      document_path: "input.docx",
      output_path: "output.docx",
      document_bundle: undefined,
      chat_projection: undefined,
      template_projection: undefined,
      template_config: undefined,
      semantic_tags: ["tag-a"],
      executed_patch_keys: ["idem-1"],
      diagnostics: [{ stage: "write_tool", executed: true }],
      artifact_refs: [{ kind: "docx", path: "output.docx" }]
    } as never);

    const restored = await checkpointer.load("thread-1");

    expect(restored).toBeDefined();
    const state = restored as {
      messages: AIMessage[];
      executed_patch_keys: string[];
      diagnostics: Array<Record<string, unknown>>;
      artifact_refs: Array<{ kind: string; path: string }>;
    };
    expect(state.executed_patch_keys).toEqual(["idem-1"]);
    expect(state.messages[0]).toBeInstanceOf(AIMessage);
    expect(state.messages[0].content).toBe("checkpoint reply");
    expect(state.diagnostics[0].stage).toBe("write_tool");
    expect(state.artifact_refs[0].path).toBe("output.docx");

    checkpointer.close();
  });

  it("resumes messages and durable document state across turns through MemorySaver", async () => {
    const fixture = await createGraphFixture();
    const checkpointer = new MemorySaver();
    const firstModel = new SequenceModelAdapter([
      new AIMessage({
        content: "write the first turn",
        tool_calls: [{
          id: "native-checkpoint-write",
          name: "write_document",
          args: {
            request_id: "native-checkpoint-write",
            operation: "set_text",
            target: {
              kind: "patch_targets",
              patch_target_ids: [fixture.targetId],
              patch_part_paths: [fixture.partPath]
            },
            payload: { value: "native checkpoint text" }
          } satisfies WriteToolInput
        }]
      }),
      new AIMessage("first turn completed")
    ]);

    const first = await runDocumentAgentGraph({
      thread_id: "native-checkpoint-resume",
      document_path: fixture.docxPath,
      user_message: "first turn request"
    }, nativeCheckpointDeps(firstModel, checkpointer));
    expect(first.state.docx_patch_ledger).toHaveLength(1);
    expect(first.state.docx_validation_report?.valid).toBe(true);
    expect(first.state.artifact_refs).toHaveLength(1);

    const secondModel = new CapturingModelAdapter("second turn completed");
    const second = await runDocumentAgentGraph({
      thread_id: "native-checkpoint-resume",
      document_path: fixture.docxPath,
      user_message: "explain the second turn, do not modify"
    }, nativeCheckpointDeps(secondModel, checkpointer));

    expect(secondModel.seenText).toEqual(expect.arrayContaining([
      "first turn request",
      "first turn completed"
    ]));
    expect(second.state.messages.some((message) => message.content === "first turn request")).toBe(true);
    expect(second.state.messages.some((message) => message.content === "first turn completed")).toBe(true);
    expect(second.state.checkpoint_schema_version).toBe(3);
    expect(second.state.docx_patch_ledger).toEqual(first.state.docx_patch_ledger);
    expect(second.state.pending_materialization).toBe(first.state.pending_materialization);
    expect(second.state.mutation_revision).toBe(first.state.mutation_revision);
    expect(second.state.last_materialized_revision).toBe(first.state.last_materialized_revision);
    expect(second.state.docx_validation_report).toEqual(first.state.docx_validation_report);
    expect(second.state.artifact_refs).toEqual(first.state.artifact_refs);
  });

  it("stores v3 graph fields as independent minimal checkpoint channels", async () => {
    const fixture = await createGraphFixture();
    const checkpointer = new MemorySaver();

    await runDocumentAgentGraph({
      thread_id: "native-checkpoint-channels",
      document_path: fixture.docxPath,
      user_message: "explain this document, do not modify"
    }, nativeCheckpointDeps(new SequenceModelAdapter([new AIMessage("explained")]), checkpointer));

    const tuple = await checkpointer.getTuple({ configurable: { thread_id: "native-checkpoint-channels" } });
    const channels = tuple?.checkpoint.channel_values;
    expect(channels).toMatchObject({
      checkpoint_schema_version: 3,
      messages: expect.any(Array),
      docx_patch_ledger: expect.any(Array),
      pending_materialization: false,
      mutation_revision: 0,
      last_materialized_revision: 0,
      artifact_refs: expect.any(Array)
    });
    expect(channels).not.toHaveProperty("state");
    expect(channels).not.toHaveProperty("document_bundle");
    expect(channels).not.toHaveProperty("docx_transaction_id");
  });
});

function nativeCheckpointDeps(model: RuntimeModelAdapter, checkpointer: MemorySaver) {
  return { model, checkpointer };
}

class SequenceModelAdapter implements RuntimeModelAdapter {
  private index = 0;

  constructor(private readonly replies: AIMessage[]) {}

  async invoke(_messages: BaseMessage[], _input: RuntimeInput): Promise<AIMessage> {
    return this.replies[this.index++] ?? new AIMessage("completed");
  }
}

class CapturingModelAdapter implements RuntimeModelAdapter {
  seenText: string[] = [];

  constructor(private readonly reply: string) {}

  async invoke(messages: BaseMessage[], _input: RuntimeInput): Promise<AIMessage> {
    this.seenText = messages.map((message) =>
      typeof message.content === "string" ? message.content : JSON.stringify(message.content)
    );
    return new AIMessage(this.reply);
  }
}

async function createGraphFixture(): Promise<{ docxPath: string; targetId: string; partPath: string }> {
  const dir = await makeTempDir();
  const docxPath = path.join(dir, "native-checkpoint.docx");
  await writePhaseOneFixtureDocx(docxPath);
  const bundle = await parseDocumentBundle({ docxPath, mediaDir: path.join(dir, "media") });
  const target = bundle.document_ast.patchTargets.find((entry) => entry.target_kind === "inline");
  if (!target) throw new Error("fixture has no inline patch target");
  return { docxPath, targetId: target.id, partPath: target.part_path };
}
