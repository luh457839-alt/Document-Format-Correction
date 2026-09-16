import { afterEach, describe, expect, it } from "vitest";
import { mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { SESSION_COMMAND_TYPES, runSessionCliRequest } from "../runtime/session-cli.js";
import { writePhaseOneFixtureDocx } from "./test-fixtures.js";
import { parseDocumentBundle } from "../document-core/parse-document-bundle.js";

const tempDirs: string[] = [];

async function makeTempDir(): Promise<string> {
  const dir = await mkdtemp(path.join(os.tmpdir(), "session-cli-"));
  tempDirs.push(dir);
  return dir;
}

afterEach(async () => {
  await Promise.all(tempDirs.splice(0).map((dir) => rm(dir, { recursive: true, force: true })));
});

describe("session CLI", () => {
  it("exports the Python bridge command set", () => {
    expect(SESSION_COMMAND_TYPES).toEqual([
      "create_session",
      "list_sessions",
      "submit_turn",
      "attach_document",
      "get_session",
      "get_turn_run_status",
      "update_session",
      "delete_session",
      "replay_events",
      "prune_events",
      "memory_get",
      "memory_list",
      "memory_put",
      "memory_delete"
    ]);
  });

  it("supports explicit runtime event retention pruning", async () => {
    const dir = await makeTempDir();
    const stateDbPath = path.join(dir, "state.db");
    const eventDbPath = path.join(dir, "events.db");
    const { RuntimeEventLog } = await import("../runtime/event-log.js");
    const log = new RuntimeEventLog(eventDbPath);
    log.append({ schema_version: 1, event_id: "old-event", run_id: "old-run", thread_id: "t", seq: 0, occurred_at: "2026-01-01T00:00:00.000Z", type: "run.started", source: "test", payload: {} });
    log.append({ schema_version: 1, event_id: "new-event", run_id: "new-run", thread_id: "t", seq: 0, occurred_at: "2026-02-01T00:00:00.000Z", type: "run.started", source: "test", payload: {} });
    log.close();
    const result = await runSessionCliRequest({ command: { type: "prune_events", before: "2026-02-01T00:00:00.000Z" }, runtimeOptions: { stateDbPath, eventDbPath } });
    expect(result).toEqual({ cutoff: "2026-02-01T00:00:00.000Z", deletedEvents: 1 });
  });

  it("persists explicit memory CRUD and replays a submitted turn lifecycle", async () => {
    const dir = await makeTempDir();
    const stateDbPath = path.join(dir, "state.db");
    const memoryRoot = path.join(dir, "memory");
    const runtimeOptions = { stateDbPath, eventDbPath: path.join(dir, "events.db"), memoryRoot, memoryEnabled: true };
    const namespace = { profile_id: "user-1", project_id: "project-1", memory_type: "semantic" };

    const put = await runSessionCliRequest({ command: { type: "memory_put", namespace, key: "preference", value: { language: "zh" }, summary: "Chinese" }, runtimeOptions });
    expect(put).toMatchObject({ memory: { key: "preference", revision: 1 } });
    expect(await runSessionCliRequest({ command: { type: "memory_get", namespace, key: "preference" }, runtimeOptions })).toMatchObject({ memory: { value: { language: "zh" } } });
    expect(await runSessionCliRequest({ command: { type: "memory_list", namespace }, runtimeOptions })).toMatchObject({ memories: [expect.objectContaining({ key: "preference" })] });
    expect(await runSessionCliRequest({ command: { type: "memory_delete", namespace, key: "preference" }, runtimeOptions })).toEqual({ deletedMemoryKey: "preference" });

    await runSessionCliRequest({ command: { type: "create_session", sessionId: "event-session" }, runtimeOptions });
    const submitted = await runSessionCliRequest({ command: { type: "submit_turn", sessionId: "event-session", userInput: "event request" }, runtimeOptions });
    const turnRunId = (submitted.turnRun as { turnRunId: string }).turnRunId;
    const replayed = await runSessionCliRequest({ command: { type: "replay_events", sessionId: "event-session", runId: turnRunId }, runtimeOptions });
    expect(replayed).toMatchObject({ events: [expect.objectContaining({ type: "run.started", seq: 0 }), expect.objectContaining({ type: "run.completed", seq: 1 })] });
  });

  it("supports session CRUD and turn-run status with the bridge JSON shape", async () => {
    const dir = await makeTempDir();
    const stateDbPath = path.join(dir, "state.db");

    const created = await runSessionCliRequest({
      command: { type: "create_session", sessionId: "chat-main" },
      runtimeOptions: { stateDbPath }
    });
    expect(created).toMatchObject({ session: { sessionId: "chat-main", title: "chat-main", turns: [] } });
    expect((await readFile(stateDbPath)).subarray(0, 16).toString("utf8")).toBe("SQLite format 3\0");

    const submitted = await runSessionCliRequest({
      command: { type: "submit_turn", sessionId: "chat-main", userInput: "你好", forceMode: "chat" },
      runtimeOptions: { stateDbPath }
    });
    expect(submitted).toMatchObject({
      session: { sessionId: "chat-main" },
      response: { mode: "chat", goal: "你好", content: expect.stringContaining("你好") }
    });

    const turnRunStatus = await runSessionCliRequest({
      command: { type: "get_turn_run_status", sessionId: "chat-main" },
      runtimeOptions: { stateDbPath }
    });
    expect(turnRunStatus).toMatchObject({
      turnRun: {
        sessionId: "chat-main",
        status: "completed",
        mode: "chat",
        steps: expect.arrayContaining([expect.objectContaining({ id: "generate_reply", status: "completed" })])
      }
    });

    const attached = await runSessionCliRequest({
      command: { type: "attach_document", sessionId: "chat-main", docxPath: "D:/docs/input.docx" },
      runtimeOptions: { stateDbPath }
    });
    expect(attached).toMatchObject({
      session: { sessionId: "chat-main", attachedDocument: { path: "D:/docs/input.docx" } }
    });

    const renamed = await runSessionCliRequest({
      command: { type: "update_session", sessionId: "chat-main", title: "新的标题" },
      runtimeOptions: { stateDbPath }
    });
    expect(renamed).toMatchObject({ session: { sessionId: "chat-main", title: "新的标题" } });

    const listed = await runSessionCliRequest({
      command: { type: "list_sessions" },
      runtimeOptions: { stateDbPath }
    });
    expect(listed).toMatchObject({ sessions: [expect.objectContaining({ sessionId: "chat-main", title: "新的标题" })] });

    const got = await runSessionCliRequest({
      command: { type: "get_session", sessionId: "chat-main" },
      runtimeOptions: { stateDbPath }
    });
    expect(got).toMatchObject({ session: { sessionId: "chat-main", title: "新的标题" } });

    const deleted = await runSessionCliRequest({
      command: { type: "delete_session", sessionId: "chat-main" },
      runtimeOptions: { stateDbPath }
    });
    expect(deleted).toEqual({ deletedSessionId: "chat-main" });
  });

  it("imports a legacy JSON store on first access and preserves session and turn shapes", async () => {
    const dir = await makeTempDir();
    const stateDbPath = path.join(dir, "state.db");
    const legacySession = {
      sessionId: "legacy-session",
      title: "Legacy title",
      turns: [{
        turnRunId: "legacy-turn-1",
        userInput: "legacy request",
        response: { mode: "chat", goal: "legacy request", content: "legacy response" }
      }],
      attachedDocument: { path: "D:/docs/legacy.docx" }
    };
    const legacyTurnRun = {
      sessionId: "legacy-session",
      status: "completed",
      mode: "chat",
      steps: [{ id: "generate_reply", status: "completed" }]
    };
    const legacyJson = JSON.stringify({
      sessions: { "legacy-session": legacySession },
      turnRuns: { "legacy-turn-1": legacyTurnRun }
    }, null, 2);
    await writeFile(stateDbPath, legacyJson, "utf8");

    const got = await runSessionCliRequest({
      command: { type: "get_session", sessionId: "legacy-session" },
      runtimeOptions: { stateDbPath }
    });
    expect(got).toEqual({ session: legacySession });
    expect((await readFile(stateDbPath)).subarray(0, 16).toString("utf8")).toBe("SQLite format 3\0");
    const backupsAfterOpen = (await readdir(dir)).filter((name) => name.endsWith(".legacy.json"));
    expect(backupsAfterOpen).toHaveLength(1);
    expect(JSON.parse(await readFile(path.join(dir, backupsAfterOpen[0]), "utf8"))).toEqual({
      sessions: { "legacy-session": legacySession },
      turnRuns: { "legacy-turn-1": legacyTurnRun }
    });

    const status = await runSessionCliRequest({
      command: { type: "get_turn_run_status", sessionId: "legacy-session", turnRunId: "legacy-turn-1" },
      runtimeOptions: { stateDbPath }
    });
    expect(status).toEqual({ turnRun: { turnRunId: "legacy-turn-1", ...legacyTurnRun } });

    const updated = await runSessionCliRequest({
      command: { type: "update_session", sessionId: "legacy-session", title: "Migrated title" },
      runtimeOptions: { stateDbPath }
    });
    expect(updated).toEqual({ session: { ...legacySession, title: "Migrated title" } });

    expect((await readFile(stateDbPath)).subarray(0, 16).toString("utf8")).toBe("SQLite format 3\0");
  });

  it("routes an attached-document turn through the graph and document kernel", async () => {
    const dir = await makeTempDir();
    const stateDbPath = path.join(dir, "state.json");
    const docxPath = path.join(dir, "input.docx");
    await writePhaseOneFixtureDocx(docxPath);
    const bundle = await parseDocumentBundle({ docxPath, mediaDir: path.join(dir, "media") });
    const target = bundle.document_ast.patchTargets.find((entry) => entry.target_kind === "inline");
    if (!target) throw new Error("fixture has no inline patch target");

    await runSessionCliRequest({ command: { type: "create_session", sessionId: "kernel-session" }, runtimeOptions: { stateDbPath } });
    await runSessionCliRequest({ command: { type: "attach_document", sessionId: "kernel-session", docxPath }, runtimeOptions: { stateDbPath } });
    const previous = process.env.DFC_TEST_STATIC_MODEL;
    process.env.DFC_TEST_STATIC_MODEL = "1";
    try {
      const result = await runSessionCliRequest({
        command: { type: "submit_turn", sessionId: "kernel-session", userInput: "修改正文" },
        runtimeOptions: {
          stateDbPath,
          testModelSteps: [
            {
              type: "ai",
              text: "执行写入。",
              toolCalls: [{
                id: "session-write",
                name: "write_document",
                args: {
                  request_id: "session-write",
                  operation: "set_text",
                  target: { kind: "patch_targets", patch_target_ids: [target.id], patch_part_paths: [target.part_path] },
                  payload: { value: "Session kernel 输出" }
                }
              }]
            },
            { type: "ai", text: "已完成。" }
          ]
        }
      });
      expect(result).toMatchObject({
        response: {
          mode: "chat",
          goal: "修改正文",
          content: "已完成。",
          outputDocxPath: expect.stringContaining(".docx"),
          diagnostics: expect.any(Array),
          validation: { valid: true },
          artifact: { kind: "docx", path: expect.stringContaining(".docx") },
          runtimeOutcome: { status: "completed", artifact: { kind: "docx" } }
        },
        turnRun: { status: "completed" }
      });
    } finally {
      if (previous === undefined) delete process.env.DFC_TEST_STATIC_MODEL;
      else process.env.DFC_TEST_STATIC_MODEL = previous;
    }
  });

  it("marks a pure no-op attached-document turn failed from the canonical runtime outcome", async () => {
    const dir = await makeTempDir();
    const stateDbPath = path.join(dir, "state.db");
    const docxPath = path.join(dir, "input.docx");
    await writePhaseOneFixtureDocx(docxPath);
    const bundle = await parseDocumentBundle({ docxPath, mediaDir: path.join(dir, "media") });
    const target = bundle.document_ast.patchTargets.find((entry) => entry.target_kind === "inline");
    if (!target?.text) throw new Error("fixture has no inline patch target");

    await runSessionCliRequest({ command: { type: "create_session", sessionId: "noop-session" }, runtimeOptions: { stateDbPath } });
    await runSessionCliRequest({ command: { type: "attach_document", sessionId: "noop-session", docxPath }, runtimeOptions: { stateDbPath } });
    const previous = process.env.DFC_TEST_STATIC_MODEL;
    process.env.DFC_TEST_STATIC_MODEL = "1";
    try {
      const result = await runSessionCliRequest({
        command: { type: "submit_turn", sessionId: "noop-session", userInput: "写入相同文本" },
        runtimeOptions: {
          stateDbPath,
          testModelSteps: writeSteps("noop", "set_text", target, { value: target.text })
        }
      });
      expect(result).toMatchObject({
        response: { runtimeOutcome: { status: "failed" } },
        turnRun: { status: "failed" }
      });
    } finally {
      if (previous === undefined) delete process.env.DFC_TEST_STATIC_MODEL;
      else process.env.DFC_TEST_STATIC_MODEL = previous;
    }
  });

  it("continues from the previous artifact and reports the latest turn run", async () => {
    const dir = await makeTempDir();
    const stateDbPath = path.join(dir, "state.json");
    const docxPath = path.join(dir, "input.docx");
    await writePhaseOneFixtureDocx(docxPath);
    const original = await parseDocumentBundle({ docxPath, mediaDir: path.join(dir, "media-original") });
    const target = original.document_ast.patchTargets.find((entry) => entry.target_kind === "inline");
    if (!target) throw new Error("fixture has no inline patch target");
    await runSessionCliRequest({ command: { type: "create_session", sessionId: "multi-turn" }, runtimeOptions: { stateDbPath } });
    await runSessionCliRequest({ command: { type: "attach_document", sessionId: "multi-turn", docxPath }, runtimeOptions: { stateDbPath } });
    const previous = process.env.DFC_TEST_STATIC_MODEL;
    process.env.DFC_TEST_STATIC_MODEL = "1";
    try {
      const first = await runSessionCliRequest({
        command: { type: "submit_turn", sessionId: "multi-turn", userInput: "first" },
        runtimeOptions: { stateDbPath, testModelSteps: writeSteps("first", "set_text", target, { value: "first turn text" }) }
      });
      const second = await runSessionCliRequest({
        command: { type: "submit_turn", sessionId: "multi-turn", userInput: "second" },
        runtimeOptions: { stateDbPath, testModelSteps: writeSteps("second", "set_font", target, { font_name: "Arial" }) }
      });
      const artifact = String((second.response as Record<string, unknown>).outputDocxPath);
      const reparsed = await parseDocumentBundle({ docxPath: artifact, mediaDir: path.join(dir, "media-final") });
      expect(reparsed.document_ast.inlineNodes.some((node) => node.text === "first turn text")).toBe(true);
      const latest = await runSessionCliRequest({
        command: { type: "get_turn_run_status", sessionId: "multi-turn" },
        runtimeOptions: { stateDbPath }
      });
      expect((latest.turnRun as Record<string, unknown>).turnRunId).toBe((second.turnRun as Record<string, unknown>).turnRunId);
      expect((latest.turnRun as Record<string, unknown>).turnRunId).not.toBe((first.turnRun as Record<string, unknown>).turnRunId);
    } finally {
      if (previous === undefined) delete process.env.DFC_TEST_STATIC_MODEL;
      else process.env.DFC_TEST_STATIC_MODEL = previous;
    }
  });

  it("does not carry a previous failed diagnostic into a later successful turn", async () => {
    const dir = await makeTempDir();
    const stateDbPath = path.join(dir, "state.db");
    const docxPath = path.join(dir, "input.docx");
    await writePhaseOneFixtureDocx(docxPath);
    const bundle = await parseDocumentBundle({ docxPath, mediaDir: path.join(dir, "media") });
    const target = bundle.document_ast.patchTargets.find((entry) => entry.target_kind === "inline");
    if (!target) throw new Error("fixture has no inline patch target");
    await runSessionCliRequest({ command: { type: "create_session", sessionId: "retry-session" }, runtimeOptions: { stateDbPath } });
    await runSessionCliRequest({ command: { type: "attach_document", sessionId: "retry-session", docxPath }, runtimeOptions: { stateDbPath } });
    const previous = process.env.DFC_TEST_STATIC_MODEL;
    process.env.DFC_TEST_STATIC_MODEL = "1";
    try {
      const failed = await runSessionCliRequest({
        command: { type: "submit_turn", sessionId: "retry-session", userInput: "invalid" },
        runtimeOptions: { stateDbPath, testModelSteps: writeSteps("bad", "set_text", { id: "missing-target", part_path: target.part_path }, { value: "bad" }) }
      });
      expect(failed).toMatchObject({ turnRun: { status: "failed" }, response: { runtimeOutcome: { status: "failed" } } });

      const retried = await runSessionCliRequest({
        command: { type: "submit_turn", sessionId: "retry-session", userInput: "retry" },
        runtimeOptions: { stateDbPath, testModelSteps: writeSteps("good", "set_text", target, { value: "retry succeeded" }) }
      });
      expect(retried).toMatchObject({ turnRun: { status: "completed" }, response: { runtimeOutcome: { status: "completed" } } });
      expect((retried.response as Record<string, unknown>).runtimeOutcome).not.toMatchObject({
        diagnostics: [expect.objectContaining({ error_code: "E_PATCH_TARGET_NOT_FOUND" })]
      });
    } finally {
      if (previous === undefined) delete process.env.DFC_TEST_STATIC_MODEL;
      else process.env.DFC_TEST_STATIC_MODEL = previous;
    }
  });
});

function writeSteps(
  id: string,
  operation: "set_text" | "set_font",
  target: { id: string; part_path: string },
  payload: Record<string, unknown>
) {
  return [
    {
      type: "ai" as const,
      text: "execute",
      toolCalls: [{
        id: `${id}-tool`,
        name: "write_document",
        args: {
          request_id: `${id}-request`,
          operation,
          target: { kind: "patch_targets" as const, patch_target_ids: [target.id], patch_part_paths: [target.part_path] },
          payload
        }
      }]
    },
    { type: "ai" as const, text: "completed" }
  ];
}
