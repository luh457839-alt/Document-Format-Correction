import { describe, expect, it } from "vitest";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import Database from "better-sqlite3";
import { RuntimeEventSchema } from "../runtime/runtime-events.js";
import { FileMemoryStore } from "../runtime/memory-store.js";
import { RuntimeEventLog } from "../runtime/event-log.js";
import { mapRuntimeEvent, appendRuntimeEventSoft } from "../runtime/runtime-event-mapper.js";

describe("agent modernization foundations", () => {
  it("validates versioned runtime events and contiguous sequence metadata", () => {
    const event = RuntimeEventSchema.parse({
      schema_version: 1, event_id: "e1", run_id: "r1", thread_id: "t1", seq: 1,
      occurred_at: new Date().toISOString(), type: "run.started", source: "test", payload: {}
    });
    expect(event.schema_version).toBe(1);
    expect(event.seq).toBe(1);
  });

  it("keeps file memory isolated by namespace and writes json plus markdown", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-memory-"));
    try {
      const store = new FileMemoryStore(root, true);
      await store.put({ profile_id: "p1", project_id: "x", memory_type: "semantic" }, "tone", { value: "formal" }, "Formal tone");
      expect((await store.get({ profile_id: "p1", project_id: "x", memory_type: "semantic" }, "tone"))?.value).toEqual({ value: "formal" });
      expect(await store.get({ profile_id: "p2", project_id: "x", memory_type: "semantic" }, "tone")).toBeUndefined();
      expect(await readFile(path.join(root, "p1", "x", "semantic", "tone.md"), "utf8")).toContain("Formal tone");
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("deduplicates events and replays by run and sequence", async () => {
    const db = new Database(":memory:");
    const log = new RuntimeEventLog(db);
    const event = { schema_version: 1 as const, event_id: "e1", run_id: "r1", thread_id: "t1", seq: 1, occurred_at: new Date().toISOString(), type: "run.started" as const, source: "test", payload: {} };
    expect(log.append(event)).toBe(true);
    expect(log.append(event)).toBe(false);
    expect(log.replay("r1")).toHaveLength(1);
    expect(log.replay("r1", -1, "t1")).toHaveLength(1);
    expect(log.replay("r1", -1, "other-thread")).toHaveLength(0);
    db.close();
  });

  it("prunes events explicitly by retention cutoff without touching newer runs", () => {
    const db = new Database(":memory:");
    const log = new RuntimeEventLog(db);
    const event = (run_id: string, seq: number, occurred_at: string) => ({
      schema_version: 1 as const,
      event_id: `${run_id}-${seq}`,
      run_id,
      thread_id: "t1",
      seq,
      occurred_at,
      type: "run.started" as const,
      source: "test",
      payload: {}
    });
    log.append(event("old", 0, "2026-01-01T00:00:00.000Z"));
    log.append(event("new", 0, "2026-02-01T00:00:00.000Z"));
    expect(log.pruneBefore("2026-02-01T00:00:00.000Z")).toBe(1);
    expect(log.replay("old")).toHaveLength(0);
    expect(log.replay("new")).toHaveLength(1);
    db.close();
  });

  it("creates parent directories for a file-backed global event log", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-events-"));
    const eventPath = path.join(root, "nested", "runtime-events.sqlite");
    const log = new RuntimeEventLog(eventPath);
    expect(log.append({ schema_version: 1, event_id: "path-e1", run_id: "path-r", thread_id: "path-t", seq: 0, occurred_at: new Date().toISOString(), type: "run.started", source: "test", payload: {} })).toBe(true);
    expect(log.replay("path-r", -1, "path-t")).toHaveLength(1);
    log.close();
    await expect(readFile(eventPath)).resolves.toBeTruthy();
    await rm(root, { recursive: true, force: true });
  });

  it("maps lifecycle event inputs and soft-fails append errors", async () => {
    const mapped = mapRuntimeEvent({ thread_id: "t", run_id: "r", seq: 2, type: "tool.completed", source: "graph", payload: { tool: "x" } });
    expect(mapped.schema_version).toBe(1);
    expect(mapped.type).toBe("tool.completed");
    const result = appendRuntimeEventSoft({ append: () => { throw new Error("db unavailable"); } } as never, mapped);
    expect(result).toEqual({ appended: false, warning: "db unavailable" });
  });
});
