import Database from "better-sqlite3";
import { mkdirSync } from "node:fs";
import path from "node:path";
import { RuntimeEventSchema } from "./runtime-events.js";
import type { RuntimeEvent } from "./contracts.js";

export class RuntimeEventLog {
  private readonly db: any;
  private readonly ownsDb: boolean;
  constructor(dbOrPath: any = process.env.DFC_RUNTIME_EVENT_DB ?? path.resolve("agent_workspace", "runtime-events.sqlite")) {
    if (typeof dbOrPath === "string") {
      mkdirSync(path.dirname(path.resolve(dbOrPath)), { recursive: true });
      this.db = new Database(dbOrPath);
      this.ownsDb = true;
    } else {
      this.db = dbOrPath;
      this.ownsDb = false;
    }
    this.db.exec("CREATE TABLE IF NOT EXISTS runtime_events (thread_id TEXT NOT NULL, run_id TEXT NOT NULL, seq INTEGER NOT NULL, event_id TEXT NOT NULL, occurred_at TEXT NOT NULL DEFAULT '', payload_json TEXT NOT NULL, PRIMARY KEY(thread_id, run_id, seq), UNIQUE(event_id))");
    const columns = this.db.prepare("PRAGMA table_info(runtime_events)").all() as Array<{ name: string }>;
    if (!columns.some((column) => column.name === "occurred_at")) {
      this.db.exec("ALTER TABLE runtime_events ADD COLUMN occurred_at TEXT NOT NULL DEFAULT ''");
      this.db.exec("UPDATE runtime_events SET occurred_at = json_extract(payload_json, '$.occurred_at') WHERE occurred_at = ''");
    }
  }
  append(event: RuntimeEvent): boolean { const value = RuntimeEventSchema.parse(event); const result = this.db.prepare("INSERT OR IGNORE INTO runtime_events(thread_id,run_id,seq,event_id,occurred_at,payload_json) VALUES (?,?,?,?,?,?)").run(value.thread_id, value.run_id, value.seq, value.event_id, value.occurred_at, JSON.stringify(value)); return result.changes > 0; }
  replay(runId: string, afterSeq = -1, threadId?: string): RuntimeEvent[] {
    const rows = threadId
      ? this.db.prepare("SELECT payload_json FROM runtime_events WHERE thread_id = ? AND run_id = ? AND seq > ? ORDER BY seq").all(threadId, runId, afterSeq)
      : this.db.prepare("SELECT payload_json FROM runtime_events WHERE run_id = ? AND seq > ? ORDER BY seq").all(runId, afterSeq);
    return (rows as Array<{payload_json:string}>).map(r => RuntimeEventSchema.parse(JSON.parse(r.payload_json)) as RuntimeEvent);
  }
  /**
   * Explicitly remove events older than an ISO-8601 cutoff.
   *
   * Event retention is intentionally opt-in: callers must choose the cutoff
   * and can record the returned deletion count in their audit trail. Events
   * at or newer than the cutoff are left untouched.
   */
  pruneBefore(cutoff: string): number {
    const parsed = new Date(cutoff);
    if (!Number.isFinite(parsed.getTime())) {
      throw new Error(`invalid event retention cutoff: ${cutoff}`);
    }
    const normalizedCutoff = parsed.toISOString();
    const result = this.db
      .prepare("DELETE FROM runtime_events WHERE occurred_at < ?")
      .run(normalizedCutoff);
    return Number(result.changes ?? 0);
  }
  close(): void { if (this.ownsDb) this.db.close(); }
}
