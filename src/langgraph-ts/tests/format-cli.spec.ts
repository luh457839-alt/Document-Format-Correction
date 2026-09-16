import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { parseDocumentBundle } from "../document-core/parse-document-bundle.js";
import { runFormatCliRequest } from "../runtime/format-cli.js";
import type { WriteToolInput } from "../tooling/contracts.js";
import { writePhaseOneFixtureDocx } from "./test-fixtures.js";
import { RuntimeEventLog } from "../runtime/event-log.js";

const tempDirs: string[] = [];

async function makeTempDir(): Promise<string> {
  const dir = await mkdtemp(path.join(os.tmpdir(), "format-cli-"));
  tempDirs.push(dir);
  return dir;
}

beforeEach(() => {
  tempDirs.length = 0;
});

afterEach(async () => {
  await Promise.all(tempDirs.splice(0).map((dir) => rm(dir, { recursive: true, force: true })));
});

describe("format CLI", () => {
  it("replays persisted runtime events without requiring a document input", async () => {
    const dir = await makeTempDir();
    const eventDbPath = path.join(dir, "events.sqlite");
    const log = new RuntimeEventLog(eventDbPath);
    log.append({ schema_version: 1, event_id: "format-replay-event", run_id: "format-replay-run", thread_id: "format-thread", seq: 0, occurred_at: new Date().toISOString(), type: "run.started", source: "test", payload: {} });
    log.close();
    const result = await runFormatCliRequest({ type: "replay_events", runId: "format-replay-run", eventDbPath });
    expect(result).toMatchObject({ runId: "format-replay-run", events: [expect.objectContaining({ type: "run.started" })] });
  });
  it("rejects test_model_steps unless the static model test gate is enabled", async () => {
    const fixture = await createFixture();

    await expect(
      runFormatCliRequest(
        {
          thread_id: "format-cli-static-model-disabled-thread",
          document_path: fixture.docxPath,
          user_message: "写入新文本",
          test_model_steps: [{ type: "ai", text: "不应被执行。" }]
        },
        { env: {} }
      )
    ).rejects.toMatchObject({
      code: "E_FORMAT_CLI_TEST_MODEL_DISABLED"
    });
  });

  it("returns no-op diagnostics without an output docx path", async () => {
    const fixture = await createFixture();
    const writeInput = buildSetTextInput(fixture, fixture.firstText, "format-cli-noop");

    const result = await runFormatCliRequest(
      {
        thread_id: "format-cli-noop-thread",
        document_path: fixture.docxPath,
        user_message: "写入相同文本",
        test_model_steps: [
          {
            type: "ai",
            text: "调用写工具写入相同文本。",
            toolCalls: [{ id: "tool-call-noop", name: "write_document", args: writeInput }]
          },
          { type: "ai", text: "未产生实际改动。" }
        ]
      },
      { env: { DFC_TEST_STATIC_MODEL: "1" } }
    );

    expect(result.response.outputDocxPath).toBeUndefined();
    expect(result.response.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          stage: "write_tool",
          request_id: "format-cli-noop",
          executed: true,
          mutation_changed: false,
          error_code: "E_PATCH_NO_EFFECT"
        })
      ])
    );
    expect(result.response.runtimeDiagnostics).toEqual(result.response.diagnostics);
    expect(result.response.state.diagnostics).toEqual(result.response.diagnostics);
    expect(result.response.runtimeOutcome).toMatchObject({
      status: "failed",
      diagnostics: result.response.diagnostics
    });
  });

  it("returns an output path and materialization diagnostics for effective writes", async () => {
    const fixture = await createFixture();
    const outputPath = path.join(fixture.dir, "formatted.docx");
    const writeInput = buildSetTextInput(fixture, "format CLI 有效修改", "format-cli-change");

    const result = await runFormatCliRequest(
      {
        thread_id: "format-cli-change-thread",
        document_path: fixture.docxPath,
        output_path: outputPath,
        user_message: "写入新文本",
        test_model_steps: [
          {
            type: "ai",
            text: "调用写工具写入新文本。",
            toolCalls: [{ id: "tool-call-change", name: "write_document", args: writeInput }]
          },
          { type: "ai", text: "格式修改完成。" }
        ]
      },
      { env: { DFC_TEST_STATIC_MODEL: "1" } }
    );

    const artifactPath = result.response.outputDocxPath;
    expect(artifactPath).toBeDefined();
    expect(result.response.validation).toMatchObject({ valid: true });
    expect(result.response.artifact).toEqual({ kind: "docx", path: artifactPath });
    expect(artifactPath).not.toBe(fixture.docxPath);
    expect(path.dirname(artifactPath!)).toBe(path.join(fixture.dir, ".dfc-artifacts"));
    await expect(parseDocumentBundle({ docxPath: artifactPath!, mediaDir: path.join(fixture.dir, "parsed-media") })).resolves.toBeDefined();
    expect(result.response.summary).toContain("格式修改完成");
    expect(result.response.runtimeOutcome).toMatchObject({
      status: "completed",
      artifact: { kind: "docx", path: artifactPath },
      diagnostics: result.response.diagnostics
    });
    expect(result.response.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ stage: "write_tool", request_id: "format-cli-change", mutation_changed: true }),
        expect.objectContaining({
          stage: "materialize",
          output_path: artifactPath,
          validation: expect.objectContaining({ valid: true })
        })
      ])
    );
  });
});

async function createFixture(): Promise<{
  dir: string;
  docxPath: string;
  firstTargetId: string;
  firstPartPath: string;
  firstText: string;
}> {
  const dir = await makeTempDir();
  const docxPath = path.join(dir, "input.docx");
  await writePhaseOneFixtureDocx(docxPath);
  const bundle = await parseDocumentBundle({ docxPath, mediaDir: path.join(dir, "media") });
  const inline = bundle.document_ast.inlineNodes.find((node) => node.nodeType === "text" && Boolean(node.id));
  if (!inline?.id || !inline.text) {
    throw new Error("Missing writable inline node in fixture.");
  }
  return {
    dir,
    docxPath,
    firstTargetId: `target:inline:${inline.id}`,
    firstPartPath: inline.partPath ?? "word/document.xml",
    firstText: inline.text
  };
}

function buildSetTextInput(
  fixture: { firstTargetId: string; firstPartPath: string },
  value: string,
  requestId: string
): WriteToolInput {
  return {
    request_id: requestId,
    operation: "set_text",
    target: {
      kind: "patch_targets",
      patch_target_ids: [fixture.firstTargetId],
      patch_part_paths: [fixture.firstPartPath]
    },
    payload: { value }
  };
}
