import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { randomUUID } from "node:crypto";
import { AIMessage, type BaseMessage } from "@langchain/core/messages";
import { createRuntimeModelFromConfig } from "../model/model-factory.js";
import { runDocumentAgentGraph } from "./graph.js";
import type { AgentState, RuntimeInput, RuntimeModelAdapter } from "./contracts.js";
import type { WriteToolInput } from "../tooling/contracts.js";
import { SessionRepository, type SessionRecord, type TurnRunRecord } from "./session-repository.js";
import { SqliteCheckpointer } from "./sqlite-checkpointer.js";
import { buildRuntimeOutcome } from "./runtime-outcome.js";
import Database from "better-sqlite3";
import { FileMemoryStore, type MemoryNamespace } from "./memory-store.js";
import { RuntimeEventLog } from "./event-log.js";
import { invokeWithRuntimeEvents } from "./runtime-events.js";
import { appendRuntimeEventSoft } from "./runtime-event-mapper.js";

export const SESSION_COMMAND_TYPES = ["create_session", "list_sessions", "submit_turn", "attach_document", "get_session", "get_turn_run_status", "update_session", "delete_session", "replay_events", "prune_events", "memory_get", "memory_list", "memory_put", "memory_delete"] as const;

type StaticModelStep = { type: "ai"; text: string; toolCalls?: Array<{ id: string; name: string; args: WriteToolInput }> };
type Session = SessionRecord;
type Request = { command: Record<string, unknown>; runtimeOptions?: { stateDbPath?: string; eventDbPath?: string; memoryRoot?: string; memoryEnabled?: boolean; eventPersistence?: "enabled" | "disabled"; testModelSteps?: StaticModelStep[] } };

export async function runSessionCliRequest(request: Request): Promise<Record<string, unknown>> {
  const dbPath = request.runtimeOptions?.stateDbPath;
  if (!dbPath) throw cliError("E_SESSION_STATE_PATH_REQUIRED", "stateDbPath is required");
  const repository = await SessionRepository.open(dbPath);
  const command = request.command;
  const type = String(command.type ?? "");
  if (type.startsWith("memory_")) {
    repository.close();
    return runMemoryCommand(command, request.runtimeOptions);
  }
  if (type === "replay_events") {
    const runId = requiredString(command.runId, "runId");
    const eventDb = new Database(resolveEventDbPath(request.runtimeOptions));
    try {
      const events = new RuntimeEventLog(eventDb).replay(runId, typeof command.afterSeq === "number" ? command.afterSeq : -1);
      return { runId, events, runtimeEvents: events };
    } finally { eventDb.close(); repository.close(); }
  }
  if (type === "prune_events") {
    const cutoff = requiredString(command.before, "before");
    repository.close();
    const eventDb = new Database(resolveEventDbPath(request.runtimeOptions));
    try {
      const deletedEvents = new RuntimeEventLog(eventDb).pruneBefore(cutoff);
      return { cutoff: new Date(cutoff).toISOString(), deletedEvents };
    } finally { eventDb.close(); }
  }
  if (type === "create_session") {
    const id = requiredString(command.sessionId, "sessionId");
    const session: Session = { sessionId: id, title: id, turns: [] };
    repository.putSession(session);
    repository.close();
    return { session };
  }
  if (type === "list_sessions") { const result = { sessions: repository.listSessions() }; repository.close(); return result; }
  const id = requiredString(command.sessionId, "sessionId");
  if (type === "get_session") { const result = { session: requireSession(repository, id) }; repository.close(); return result; }
  if (type === "attach_document") {
    const session = requireSession(repository, id);
    session.attachedDocument = { path: requiredString(command.docxPath, "docxPath") };
    repository.putSession(session);
    repository.close();
    return { session };
  }
  if (type === "update_session") {
    const session = requireSession(repository, id);
    session.title = String(command.title ?? session.title);
    repository.putSession(session);
    repository.close();
    return { session };
  }
  if (type === "delete_session") {
    repository.deleteSession(id);
    repository.close();
    return { deletedSessionId: id };
  }
  if (type === "submit_turn") {
    const session = requireSession(repository, id);
    const userInput = requiredString(command.userInput, "userInput");
    const turnRunId = `${id}-${randomUUID()}`;
    const eventDb = new Database(resolveEventDbPath(request.runtimeOptions));
    const eventLog = request.runtimeOptions?.eventPersistence === "disabled" ? undefined : new RuntimeEventLog(eventDb);
    let response: Record<string, unknown>;
    try {
      if (session.attachedDocument) {
        response = await runAttachedDocumentTurn(session, userInput, command, request.runtimeOptions?.testModelSteps, repository, eventLog, turnRunId);
      } else {
        const events = invokeWithRuntimeEvents({ thread_id: id, run_id: turnRunId, source: "session-cli", invoke: async () => ({ mode: "chat", goal: userInput, content: userInput }) });
        let completed: Record<string, unknown> | undefined;
        for await (const event of events) { if (eventLog) appendRuntimeEventSoft(eventLog, event); if (event.type === "run.completed") completed = event.payload.result as Record<string, unknown>; }
        response = completed ?? { mode: "chat", goal: userInput, content: userInput };
      }
    } finally { eventLog?.close(); eventDb.close(); }
    const diagnostics = Array.isArray(response.diagnostics) ? response.diagnostics as AgentState["diagnostics"] : [];
    const outcomeStatus = readRuntimeOutcomeStatus(response);
    const failed = outcomeStatus === "failed"
      || (outcomeStatus === undefined && diagnostics.some((entry) => typeof entry.error_code === "string" && entry.error_code !== "E_PATCH_NO_EFFECT"));
    if (!failed && typeof response.outputDocxPath === "string" && response.outputDocxPath) {
      session.attachedDocument = { path: response.outputDocxPath };
    }
    session.turns.push({ turnRunId, userInput, response });
    const turnRun: TurnRunRecord = {
      sessionId: id,
      status: failed ? "failed" : "completed",
      mode: "chat",
      steps: [{ id: "generate_reply", status: "completed" }, ...(session.attachedDocument ? [{ id: "document_graph", status: failed ? "failed" : "completed" }] : [])]
    };
    repository.putTurnRun(turnRunId, turnRun);
    repository.putSession(session);
    repository.close();
    return { session, response, events: Array.isArray(response.runtimeEvents) ? response.runtimeEvents : undefined, runtimeEvents: Array.isArray(response.runtimeEvents) ? response.runtimeEvents : undefined, turnRun: { turnRunId, ...turnRun } };
  }
  if (type === "get_turn_run_status") {
    const entry = command.turnRunId
      ? { turnRunId: String(command.turnRunId), record: repository.getTurnRun(String(command.turnRunId)) }
      : repository.getLatestTurnRun(id);
    repository.close();
    return { turnRun: entry?.record ? { turnRunId: entry.turnRunId, ...entry.record } : undefined };
  }
  repository.close();
  throw cliError("E_SESSION_COMMAND_UNSUPPORTED", `Unsupported session command '${type}'.`);
}

async function runMemoryCommand(command: Record<string, unknown>, options: Request["runtimeOptions"]): Promise<Record<string, unknown>> {
  const store = new FileMemoryStore(options?.memoryRoot ?? process.env.DFC_MEMORY_ROOT ?? path.resolve("agent_workspace/memory"), options?.memoryEnabled ?? process.env.DFC_MEMORY_ENABLED === "1");
  const namespace = parseMemoryNamespace(command.namespace);
  const key = command.type === "memory_list" ? undefined : requiredString(command.key, "key");
  switch (command.type) {
    case "memory_get": return { memory: await store.get(namespace, key!) };
    case "memory_list": return { memories: await store.list(namespace) };
    case "memory_put": return { memory: await store.put(namespace, key!, command.value, typeof command.summary === "string" ? command.summary : undefined, typeof command.sourceRunId === "string" ? command.sourceRunId : undefined) };
    case "memory_delete": await store.delete(namespace, key!); return { deletedMemoryKey: key };
    default: throw cliError("E_MEMORY_COMMAND_UNSUPPORTED", `Unsupported memory command '${String(command.type)}'.`);
  }
}

function parseMemoryNamespace(value: unknown): MemoryNamespace {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw cliError("E_MEMORY_NAMESPACE_INVALID", "namespace is required");
  const namespace = value as Record<string, unknown>;
  const memoryType = namespace.memory_type;
  if (memoryType !== "semantic" && memoryType !== "episodic") throw cliError("E_MEMORY_NAMESPACE_INVALID", "namespace.memory_type must be semantic or episodic");
  return { profile_id: requiredString(namespace.profile_id, "namespace.profile_id"), project_id: requiredString(namespace.project_id, "namespace.project_id"), memory_type: memoryType };
}

function resolveEventDbPath(options: Request["runtimeOptions"]): string {
  return options?.eventDbPath ?? process.env.DFC_RUNTIME_EVENT_DB ?? path.resolve("agent_workspace", "runtime-events.sqlite");
}

async function runAttachedDocumentTurn(session: Session, userInput: string, command: Record<string, unknown>, testModelSteps?: StaticModelStep[], repository?: SessionRepository, eventLog?: RuntimeEventLog, runId?: string): Promise<Record<string, unknown>> {
  const checkpointer = repository ? new SqliteCheckpointer(repository.db).nativeSaver : undefined;
  const result = await runDocumentAgentGraph({
    thread_id: session.sessionId,
    document_path: session.attachedDocument!.path,
    user_message: userInput,
    ...(typeof command.outputPath === "string" && command.outputPath.trim() ? { output_path: command.outputPath.trim() } : {})
  }, { model: selectModel(testModelSteps), ...(checkpointer ? { checkpointer } : {}), ...(eventLog ? { event_log: eventLog } : {}), ...(runId ? { run_id: runId } : {}) });
  const artifactPath = result.artifacts.output_docx_path;
  return {
    mode: result.state.mode ?? "chat",
    goal: userInput,
    content: result.reply,
    ...(artifactPath ? { outputDocxPath: artifactPath, artifact: { kind: "docx", path: artifactPath } } : {}),
    diagnostics: result.state.diagnostics,
    validation: result.state.docx_validation_report,
    runtimeOutcome: buildRuntimeOutcome({
      summary: result.reply,
      diagnostics: result.turnDiagnostics ?? result.state.diagnostics,
      ...(artifactPath ? { artifact: { kind: "docx", path: artifactPath } } : {})
    }), runId: result.run_id, runtimeEvents: result.runtime_events, runtimeEventWarnings: result.runtime_event_warnings
  };
}

function selectModel(testModelSteps?: StaticModelStep[]): RuntimeModelAdapter {
  if (testModelSteps) {
    if (process.env.DFC_TEST_STATIC_MODEL !== "1") throw cliError("E_SESSION_CLI_TEST_MODEL_DISABLED", "testModelSteps requires DFC_TEST_STATIC_MODEL=1");
    return new StaticModelAdapter(testModelSteps);
  }
  return createRuntimeModelFromConfig("chat");
}

class StaticModelAdapter implements RuntimeModelAdapter {
  private index = 0;
  constructor(private readonly steps: StaticModelStep[]) {}
  async invoke(_messages: BaseMessage[], _input: RuntimeInput): Promise<AIMessage> {
    const step = this.steps[this.index++] ?? { type: "ai", text: "默认回复。" };
    return new AIMessage({ content: step.text, tool_calls: step.toolCalls });
  }
}

function requireSession(repository: SessionRepository, id: string): Session {
  const session = repository.getSession(id);
  if (!session) throw cliError("E_SESSION_NOT_FOUND", `Session '${id}' not found.`);
  return session;
}

function requiredString(value: unknown, name: string): string {
  if (typeof value !== "string" || !value.trim()) throw cliError("E_SESSION_CLI_INPUT_INVALID", `${name} is required`);
  return value.trim();
}

function cliError(code: string, message: string): Error { return Object.assign(new Error(message), { code }); }

function readRuntimeOutcomeStatus(response: Record<string, unknown>): "completed" | "failed" | "skipped" | undefined {
  const outcome = response.runtimeOutcome;
  if (!outcome || typeof outcome !== "object" || Array.isArray(outcome)) return undefined;
  const status = (outcome as Record<string, unknown>).status;
  return status === "completed" || status === "failed" || status === "skipped" ? status : undefined;
}
async function main(): Promise<void> {
  let outputPath = "";
  try {
    const args = parseArgs(process.argv.slice(2));
    outputPath = args.outputJson;
    const request = JSON.parse(await readFile(args.inputJson, "utf8")) as Request;
    request.runtimeOptions = { ...request.runtimeOptions, stateDbPath: request.runtimeOptions?.stateDbPath ?? process.env.DFC_SESSION_STATE_DB ?? path.resolve("../../.tmp/session-state.json"), eventDbPath: request.runtimeOptions?.eventDbPath ?? process.env.DFC_RUNTIME_EVENT_DB, memoryRoot: request.runtimeOptions?.memoryRoot ?? process.env.DFC_MEMORY_ROOT, memoryEnabled: request.runtimeOptions?.memoryEnabled ?? process.env.DFC_MEMORY_ENABLED === "1" };
    await writeFile(outputPath, JSON.stringify(await runSessionCliRequest(request), null, 2), "utf8");
  } catch (error) {
    if (outputPath) await writeFile(outputPath, JSON.stringify({ error: { code: readErrorCode(error), message: error instanceof Error ? error.message : String(error) } }, null, 2), "utf8").catch(() => undefined);
    process.exitCode = 1;
  }
}

function parseArgs(args: string[]): { inputJson: string; outputJson: string } {
  const inputIndex = args.indexOf("--input-json");
  const outputIndex = args.indexOf("--output-json");
  if (inputIndex < 0 || !args[inputIndex + 1] || outputIndex < 0 || !args[outputIndex + 1]) throw cliError("E_SESSION_CLI_INPUT_INVALID", "--input-json and --output-json are required");
  return { inputJson: args[inputIndex + 1], outputJson: args[outputIndex + 1] };
}

function readErrorCode(error: unknown): string { return typeof error === "object" && error && "code" in error && typeof error.code === "string" ? error.code : "E_SESSION_CLI_FAILED"; }
const invokedPath = process.argv[1] ? path.resolve(process.argv[1]) : "";
if (invokedPath && invokedPath === fileURLToPath(import.meta.url)) void main();
