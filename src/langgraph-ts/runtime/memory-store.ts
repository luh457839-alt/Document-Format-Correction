import { mkdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { randomUUID } from "node:crypto";

export type MemoryType = "semantic" | "episodic";
export type MemoryNamespace = { profile_id: string; project_id: string; memory_type: MemoryType };
export type MemoryRecord = { schema_version: 1; memory_id: string; namespace: MemoryNamespace; key: string; value: unknown; summary?: string; created_at: string; updated_at: string; source_run_id?: string; revision: number };

export class FileMemoryStore {
  constructor(private readonly root: string, private readonly enabled = false) {}
  private dir(ns: MemoryNamespace): string { return path.join(this.root, ...[ns.profile_id, ns.project_id, ns.memory_type].map(sanitize)); }
  async get(ns: MemoryNamespace, key: string): Promise<MemoryRecord | undefined> {
    if (!this.enabled) return undefined;
    try { return JSON.parse(await readFile(path.join(this.dir(ns), `${sanitize(key)}.json`), "utf8")) as MemoryRecord; } catch { return undefined; }
  }
  async list(ns: MemoryNamespace): Promise<MemoryRecord[]> {
    const { readdir } = await import("node:fs/promises");
    if (!this.enabled) return [];
    try { return Promise.all((await readdir(this.dir(ns))).filter(f => f.endsWith(".json")).map(async f => JSON.parse(await readFile(path.join(this.dir(ns), f), "utf8")) as MemoryRecord)); } catch { return []; }
  }
  async put(ns: MemoryNamespace, key: string, value: unknown, summary?: string, sourceRunId?: string): Promise<MemoryRecord> {
    if (!this.enabled) throw Object.assign(new Error("Memory is disabled."), { code: "E_MEMORY_DISABLED" });
    const existing = await this.get(ns, key); const now = new Date().toISOString();
    const record: MemoryRecord = { schema_version: 1, memory_id: existing?.memory_id ?? randomUUID(), namespace: ns, key, value, summary, created_at: existing?.created_at ?? now, updated_at: now, source_run_id: sourceRunId ?? existing?.source_run_id, revision: (existing?.revision ?? 0) + 1 };
    const dir = this.dir(ns); await mkdir(dir, { recursive: true }); const tmp = path.join(dir, `.${sanitize(key)}.${randomUUID()}.tmp`);
    await writeFile(tmp, JSON.stringify(record, null, 2), "utf8"); await rename(tmp, path.join(dir, `${sanitize(key)}.json`)); await writeFile(path.join(dir, `${sanitize(key)}.md`), summary ?? "", "utf8"); return record;
  }
  async delete(ns: MemoryNamespace, key: string): Promise<void> { if (!this.enabled) return; const dir = this.dir(ns); await rm(path.join(dir, `${sanitize(key)}.json`), { force: true }); await rm(path.join(dir, `${sanitize(key)}.md`), { force: true }); }
}
function sanitize(value: string): string { if (!/^[A-Za-z0-9._-]+$/.test(value) || value === "." || value === "..") throw new Error("E_MEMORY_PATH_INVALID"); return value; }
