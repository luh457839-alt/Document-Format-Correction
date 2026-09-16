import { createRuntimeEvent } from "./runtime-events.js";
import type { RuntimeEvent, RuntimeEventType } from "./contracts.js";

export type RuntimeEventMappingInput<T = unknown> = {
  thread_id: string;
  run_id: string;
  seq: number;
  type: RuntimeEventType;
  source: string;
  payload: T;
  event_id?: string;
  occurred_at?: string;
};

export function mapRuntimeEvent<T>(input: RuntimeEventMappingInput<T>): RuntimeEvent<T> {
  return createRuntimeEvent(input);
}

export function appendRuntimeEventSoft(log: Pick<{ append(event: RuntimeEvent): boolean }, "append">, event: RuntimeEvent): { appended: boolean; warning?: string } {
  try {
    return { appended: log.append(event) };
  } catch (error) {
    return { appended: false, warning: error instanceof Error ? error.message : String(error) };
  }
}
