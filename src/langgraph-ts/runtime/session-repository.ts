import Database from "better-sqlite3";
import { access, mkdir, readFile, rename } from "node:fs/promises";
import path from "node:path";

export type SessionRecord = {
  sessionId: string;
  title: string;
  turns: Array<Record<string, unknown>>;
  attachedDocument?: { path: string };
};

export type TurnRunRecord = Record<string, unknown> & {
  sessionId: string;
  status: string;
};

type LegacyDatabase = {
  sessions?: Record<string, SessionRecord>;
  turnRuns?: Record<string, TurnRunRecord>;
};

const SQLITE_HEADER = "SQLite format 3\0";

export class SessionRepository {
  readonly db: any;

  private constructor(readonly filePath: string, db: any) {
    this.db = db;
  }

  static async open(filePath: string): Promise<SessionRepository> {
    const resolved = path.resolve(filePath);
    await mkdir(path.dirname(resolved), { recursive: true });
    const legacy = await readLegacyStore(resolved);
    const db: any = new Database(resolved);
    db.pragma("journal_mode = WAL");
    db.pragma("foreign_keys = ON");
    db.pragma("busy_timeout = 5000");
    initializeSchema(db);
    const repository = new SessionRepository(resolved, db);
    if (legacy) repository.importLegacy(legacy);
    return repository;
  }

  close(): void {
    this.db.close();
  }

  getSession(sessionId: string): SessionRecord | undefined {
    const row = this.db.prepare("SELECT payload_json FROM sessions WHERE session_id = ?").get(sessionId) as { payload_json?: string } | undefined;
    return row ? JSON.parse(row.payload_json ?? "{}") as SessionRecord : undefined;
  }

  listSessions(): SessionRecord[] {
    return (this.db.prepare("SELECT payload_json FROM sessions ORDER BY updated_at ASC").all() as Array<{ payload_json: string }>).map((row) => JSON.parse(row.payload_json) as SessionRecord);
  }

  putSession(session: SessionRecord): void {
    const now = new Date().toISOString();
    this.db.prepare(`
      INSERT INTO sessions(session_id, title, attached_document_path, payload_json, updated_at)
      VALUES (@session_id, @title, @attached_document_path, @payload_json, @updated_at)
      ON CONFLICT(session_id) DO UPDATE SET
        title=excluded.title,
        attached_document_path=excluded.attached_document_path,
        payload_json=excluded.payload_json,
        updated_at=excluded.updated_at
    `).run({
      session_id: session.sessionId,
      title: session.title,
      attached_document_path: session.attachedDocument?.path ?? null,
      payload_json: JSON.stringify(session),
      updated_at: now
    });
  }

  deleteSession(sessionId: string): void {
    const tx = this.db.transaction(() => {
      this.db.prepare("DELETE FROM turn_runs WHERE session_id = ?").run(sessionId);
      this.db.prepare("DELETE FROM sessions WHERE session_id = ?").run(sessionId);
    });
    tx();
  }

  getTurnRun(turnRunId: string): TurnRunRecord | undefined {
    const row = this.db.prepare("SELECT payload_json FROM turn_runs WHERE turn_run_id = ?").get(turnRunId) as { payload_json?: string } | undefined;
    return row ? JSON.parse(row.payload_json ?? "{}") as TurnRunRecord : undefined;
  }

  getLatestTurnRun(sessionId: string): { turnRunId: string; record: TurnRunRecord } | undefined {
    const row = this.db.prepare("SELECT turn_run_id, payload_json FROM turn_runs WHERE session_id = ? ORDER BY sequence DESC LIMIT 1").get(sessionId) as { turn_run_id: string; payload_json: string } | undefined;
    return row ? { turnRunId: row.turn_run_id, record: JSON.parse(row.payload_json) as TurnRunRecord } : undefined;
  }

  putTurnRun(turnRunId: string, record: TurnRunRecord): void {
    const sequence = (this.db.prepare("SELECT COALESCE(MAX(sequence), 0) + 1 AS next FROM turn_runs WHERE session_id = ?").get(record.sessionId) as { next: number }).next;
    this.db.prepare(`
      INSERT INTO turn_runs(turn_run_id, session_id, sequence, payload_json, updated_at)
      VALUES (@turn_run_id, @session_id, @sequence, @payload_json, @updated_at)
      ON CONFLICT(turn_run_id) DO UPDATE SET payload_json=excluded.payload_json, updated_at=excluded.updated_at
    `).run({
      turn_run_id: turnRunId,
      session_id: record.sessionId,
      sequence,
      payload_json: JSON.stringify(record),
      updated_at: new Date().toISOString()
    });
  }

  private importLegacy(legacy: LegacyDatabase): void {
    const tx = this.db.transaction(() => {
      for (const [id, session] of Object.entries(legacy.sessions ?? {})) {
        this.putSession({ ...session, sessionId: session.sessionId ?? id, turns: session.turns ?? [] });
      }
      for (const [turnRunId, record] of Object.entries(legacy.turnRuns ?? {})) {
        this.putTurnRun(turnRunId, record);
      }
    });
    tx();
  }
}

async function readLegacyStore(filePath: string): Promise<LegacyDatabase | undefined> {
  let bytes: Buffer;
  try {
    await access(filePath);
    bytes = await readFile(filePath);
  } catch {
    return undefined;
  }
  if (bytes.subarray(0, SQLITE_HEADER.length).toString("utf8") === SQLITE_HEADER) return undefined;
  let parsed: LegacyDatabase;
  try {
    parsed = JSON.parse(bytes.toString("utf8")) as LegacyDatabase;
  } catch {
    return undefined;
  }
  const backup = `${filePath}.${Date.now()}.legacy.json`;
  await rename(filePath, backup);
  return parsed;
}

function initializeSchema(db: any): void {
  db.exec(`
    CREATE TABLE IF NOT EXISTS sessions (
      session_id TEXT PRIMARY KEY,
      title TEXT NOT NULL,
      attached_document_path TEXT,
      payload_json TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS turn_runs (
      turn_run_id TEXT PRIMARY KEY,
      session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
      sequence INTEGER NOT NULL,
      payload_json TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_turn_runs_session_sequence ON turn_runs(session_id, sequence);
  `);
}
