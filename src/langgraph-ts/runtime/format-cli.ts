import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { AIMessage, type BaseMessage } from "@langchain/core/messages";
import { createRuntimeModelFromConfig } from "../model/model-factory.js";
import { runDocumentAgentGraph } from "./graph.js";
import type { AgentState, RuntimeInput, RuntimeModelAdapter } from "./contracts.js";
import { buildRuntimeOutcome } from "./runtime-outcome.js";
import type { WriteToolInput } from "../tooling/contracts.js";
import { RuntimeEventLog } from "./event-log.js";
import { randomUUID } from "node:crypto";

interface FormatCliInput extends RuntimeInput {
  test_model_steps?: StaticModelStep[];
  event_db_path?: string;
  run_id?: string;
  event_persistence?: "enabled" | "disabled";
}

interface StaticModelStep {
  type: "ai";
  text: string;
  toolCalls?: Array<{
    id: string;
    name: string;
    args: WriteToolInput;
  }>;
}

export interface FormatCliResponse {
  response: {
    outputDocxPath?: string;
    summary: string;
    diagnostics: AgentState["diagnostics"];
    runtimeDiagnostics: AgentState["diagnostics"];
    runtimeOutcome: ReturnType<typeof buildRuntimeOutcome>;
    runId?: string;
    runtimeEvents?: import("./contracts.js").RuntimeEvent[];
    events?: import("./contracts.js").RuntimeEvent[];
    validation?: AgentState["docx_validation_report"];
    artifact?: { kind: "docx"; path: string };
    state: {
      mode?: AgentState["mode"];
      documentPath?: string;
      outputPath?: string;
      executedPatchKeys: string[];
      artifactRefs: AgentState["artifact_refs"];
      diagnostics: AgentState["diagnostics"];
    };
  };
}

interface RunOptions {
  env?: Record<string, string | undefined>;
}

export async function runFormatCliRequest(rawInput: unknown, options: RunOptions = {}): Promise<FormatCliResponse> {
  if (isRecord(rawInput) && rawInput.type === "replay_events") {
    return replayFormatEvents(rawInput) as unknown as FormatCliResponse;
  }
  const input = parseFormatCliInput(rawInput);
  const env = options.env ?? process.env;
  const model = selectModel(input, env);
  const eventLog = input.event_persistence === "disabled" ? undefined : new RuntimeEventLog(input.event_db_path ?? env.DFC_RUNTIME_EVENT_DB);
  try {
  const result = await runDocumentAgentGraph(input, { model, run_id: input.run_id ?? randomUUID(), event_log: eventLog, event_persistence: input.event_persistence });
  const diagnostics = (result.turnDiagnostics ?? result.state.diagnostics ?? []).concat((result.runtime_event_warnings ?? []).map((message) => ({ stage: "runtime_event", severity: "warning", error_code: "E_RUNTIME_EVENT_PERSISTENCE", message })));
  const artifact = result.artifacts.output_docx_path
    ? { kind: "docx" as const, path: result.artifacts.output_docx_path }
    : undefined;
  const runtimeOutcome = buildRuntimeOutcome({ summary: result.reply, diagnostics, artifact });
  return {
    response: {
      ...(result.artifacts.output_docx_path ? { outputDocxPath: result.artifacts.output_docx_path } : {}),
      summary: result.reply,
      diagnostics,
      runtimeDiagnostics: diagnostics,
      runtimeOutcome,
      runId: result.run_id,
      runtimeEvents: result.runtime_events,
      events: result.runtime_events,
      ...(result.state.docx_validation_report ? { validation: result.state.docx_validation_report } : {}),
      ...(artifact ? { artifact } : {}),
      state: {
        mode: result.state.mode,
        documentPath: result.state.document_path,
        outputPath: result.state.output_path,
        executedPatchKeys: result.state.executed_patch_keys,
        artifactRefs: result.state.artifact_refs,
        diagnostics
      }
    }
  };
  } finally { eventLog?.close(); }
}

function replayFormatEvents(rawInput: Record<string, unknown>): Record<string, unknown> {
  const runId = readRequiredString(rawInput, "runId");
  const log = new RuntimeEventLog(typeof rawInput.eventDbPath === "string" ? rawInput.eventDbPath : undefined);
  try { return { runId, events: log.replay(runId, typeof rawInput.afterSeq === "number" ? rawInput.afterSeq : -1, typeof rawInput.threadId === "string" ? rawInput.threadId : undefined) }; }
  finally { log.close(); }
}

function parseFormatCliInput(rawInput: unknown): FormatCliInput {
  if (!isRecord(rawInput)) {
    throw cliInputError("input JSON root must be an object.");
  }
  const threadId = readRequiredString(rawInput, "thread_id");
  const documentPath = readRequiredString(rawInput, "document_path");
  const userMessage = readRequiredString(rawInput, "user_message");
  const outputPath = readOptionalString(rawInput, "output_path");
  const testModelSteps = Array.isArray(rawInput.test_model_steps)
    ? (rawInput.test_model_steps as StaticModelStep[])
    : undefined;
  return {
    thread_id: threadId,
    document_path: documentPath,
    user_message: userMessage,
    ...(outputPath ? { output_path: outputPath } : {}),
    ...(testModelSteps ? { test_model_steps: testModelSteps } : {})
    , ...(typeof (rawInput.event_db_path ?? rawInput.eventDbPath) === "string" ? { event_db_path: (rawInput.event_db_path ?? rawInput.eventDbPath) as string } : {})
    , ...(typeof (rawInput.run_id ?? rawInput.runId) === "string" ? { run_id: (rawInput.run_id ?? rawInput.runId) as string } : {})
    , ...((rawInput.event_persistence ?? rawInput.eventPersistence) === "disabled" ? { event_persistence: "disabled" as const } : {})
  };
}

function selectModel(input: FormatCliInput, env: Record<string, string | undefined>): RuntimeModelAdapter {
  if (Array.isArray(input.test_model_steps)) {
    if (env.DFC_TEST_STATIC_MODEL === "1") {
      return new StaticModelAdapter(input.test_model_steps);
    }
    throw cliTestModelDisabledError();
  }
  return createRuntimeModelFromConfig("chat");
}

class StaticModelAdapter implements RuntimeModelAdapter {
  private index = 0;

  constructor(private readonly steps: StaticModelStep[]) {}

  async invoke(_messages: BaseMessage[], _input: RuntimeInput): Promise<AIMessage> {
    const step = this.steps[this.index] ?? { type: "ai", text: "默认回复。" };
    this.index += 1;
    return new AIMessage({
      content: step.text,
      tool_calls: step.toolCalls?.map((call) => ({
        id: call.id,
        name: call.name,
        args: call.args
      }))
    });
  }
}

async function main(): Promise<void> {
  const args = parseArgs(process.argv.slice(2));
  try {
    const rawInput = JSON.parse(await readFile(args.inputJson, "utf8")) as unknown;
    const output = await runFormatCliRequest(rawInput);
    await writeFile(args.outputJson, JSON.stringify(output, null, 2), "utf8");
  } catch (error) {
    const payload = {
      error: {
        code: readErrorCode(error),
        message: error instanceof Error ? error.message : String(error)
      }
    };
    await writeFile(args.outputJson, JSON.stringify(payload, null, 2), "utf8").catch(() => undefined);
    process.exitCode = 1;
  }
}

function parseArgs(args: string[]): { inputJson: string; outputJson: string } {
  let inputJson = "";
  let outputJson = "";
  for (let index = 0; index < args.length; index += 1) {
    const arg = args[index];
    if (arg === "--input-json") {
      inputJson = args[index + 1] ?? "";
      index += 1;
      continue;
    }
    if (arg === "--output-json") {
      outputJson = args[index + 1] ?? "";
      index += 1;
    }
  }
  if (!inputJson || !outputJson) {
    throw cliInputError("--input-json and --output-json are required.");
  }
  return { inputJson, outputJson };
}

function readRequiredString(input: Record<string, unknown>, key: string): string {
  const value = input[key];
  if (typeof value !== "string" || !value.trim()) {
    throw cliInputError(`${key} must be a non-empty string.`);
  }
  return value.trim();
}

function readOptionalString(input: Record<string, unknown>, key: string): string | undefined {
  const value = input[key];
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function cliInputError(message: string): Error {
  const error = new Error(message);
  (error as Error & { code: string }).code = "E_FORMAT_CLI_INPUT_INVALID";
  return error;
}

function cliTestModelDisabledError(): Error {
  const error = new Error("test_model_steps requires DFC_TEST_STATIC_MODEL=1.");
  (error as Error & { code: string }).code = "E_FORMAT_CLI_TEST_MODEL_DISABLED";
  return error;
}

function readErrorCode(error: unknown): string {
  if (isRecord(error) && typeof error.code === "string" && error.code.trim()) {
    return error.code.trim();
  }
  return "E_FORMAT_CLI_FAILED";
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

const invokedPath = process.argv[1] ? path.resolve(process.argv[1]) : "";
if (invokedPath && invokedPath === fileURLToPath(import.meta.url)) {
  void main();
}
