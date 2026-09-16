import { z } from "zod";
import { randomUUID } from "node:crypto";
import type { RuntimeEvent } from "./contracts.js";

export const RuntimeEventTypeSchema = z.enum([
  "run.started", "node.started", "node.updated", "tool.started", "tool.completed",
  "tool.failed", "artifact.created", "run.interrupted", "run.completed", "run.failed"
]);

export const RuntimeEventSchema = z.object({
  schema_version: z.literal(1), event_id: z.string().min(1), run_id: z.string().min(1),
  thread_id: z.string().min(1), seq: z.number().int().nonnegative(),
  occurred_at: z.string().datetime(), type: RuntimeEventTypeSchema, source: z.string().min(1),
  payload: z.unknown()
}).strict();

export type RuntimeEventInput = RuntimeEvent;
export const RuntimeEventJsonSchema = {
  $schema: "https://json-schema.org/draft/2020-12/schema",
  $id: "dfc/runtime-event.schema.v1.json", type: "object", additionalProperties: false,
  required: ["schema_version", "event_id", "run_id", "thread_id", "seq", "occurred_at", "type", "source", "payload"],
  properties: {
    schema_version: { const: 1 }, event_id: { type: "string", minLength: 1 }, run_id: { type: "string", minLength: 1 },
    thread_id: { type: "string", minLength: 1 }, seq: { type: "integer", minimum: 0 }, occurred_at: { type: "string", format: "date-time" },
    type: { enum: RuntimeEventTypeSchema.options }, source: { type: "string", minLength: 1 }, payload: {}
  }
} as const;

export function createRuntimeEvent<T>(args: Omit<RuntimeEvent<T>, "schema_version" | "event_id" | "occurred_at"> & { event_id?: string; occurred_at?: string }): RuntimeEvent<T> {
  return RuntimeEventSchema.parse({ schema_version: 1, event_id: args.event_id ?? randomUUID(), occurred_at: args.occurred_at ?? new Date().toISOString(), ...args }) as RuntimeEvent<T>;
}

export async function* invokeWithRuntimeEvents<T>(args: {
  thread_id: string; run_id: string; source?: string; invoke: () => Promise<T>;
}): AsyncGenerator<RuntimeEvent<{ result?: T; error?: string }>> {
  let seq = 0;
  const base = { thread_id: args.thread_id, run_id: args.run_id, source: args.source ?? "graph.invoke" };
  yield createRuntimeEvent({ ...base, seq: seq++, type: "run.started", payload: {} });
  try {
    const result = await args.invoke();
    yield createRuntimeEvent({ ...base, seq: seq++, type: "run.completed", payload: { result } });
  } catch (error) {
    yield createRuntimeEvent({ ...base, seq: seq++, type: "run.failed", payload: { error: error instanceof Error ? error.message : String(error) } });
    throw error;
  }
}
