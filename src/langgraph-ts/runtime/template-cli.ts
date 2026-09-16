import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { AIMessage } from "@langchain/core/messages";
import { AgentError } from "../core/errors.js";
import { runDocumentAgentGraph } from "./graph.js";
import type { RuntimeModelAdapter, TemplateTaskPayload } from "./contracts.js";
import type { WriteToolInput } from "../tooling/contracts.js";
import { buildRuntimeOutcome } from "./runtime-outcome.js";
import Database from "better-sqlite3";
import { RuntimeEventLog } from "./event-log.js";
import { randomUUID } from "node:crypto";

export interface TemplateCliDeps { runTemplate: (input: Record<string, unknown>) => Promise<Record<string, unknown>>; }
type TemplateRequest = { docxPath?: unknown; templatePath?: unknown; outputPath?: unknown; eventDbPath?: unknown; runId?: unknown; eventPersistence?: unknown };
type TemplateConfig = Record<string, unknown> & { template_meta?: Record<string, unknown>; graph_task?: { instructions?: unknown; tool_input?: unknown }; patch_blocks?: unknown };

export async function runTemplateCliRequest(rawInput: unknown): Promise<Record<string, unknown>> {
  if (!isRecord(rawInput)) throw templateError("E_TEMPLATE_INPUT_INVALID", "input root must be an object");
  if (rawInput.type === "replay_events") return replayTemplateEvents(rawInput);
  const request = rawInput as TemplateRequest;
  const docxPath = requiredString(request.docxPath, "docxPath");
  const templatePath = requiredString(request.templatePath, "templatePath");
  const config = JSON.parse(await readFile(templatePath, "utf8")) as TemplateConfig;
  const templateTask = toTemplateTask(config, templatePath);
  const outputPath = typeof request.outputPath === "string" && request.outputPath.trim() ? request.outputPath.trim() : defaultTemplateOutputPath(docxPath);
  const runId = typeof request.runId === "string" && request.runId.trim() ? request.runId.trim() : randomUUID();
  const eventPersistence = request.eventPersistence === "disabled" ? "disabled" as const : "enabled" as const;
  const eventLog = eventPersistence === "disabled" ? undefined : new RuntimeEventLog(typeof request.eventDbPath === "string" && request.eventDbPath.trim() ? request.eventDbPath.trim() : undefined);
  let result;
  try {
  result = await runDocumentAgentGraph({ thread_id: `template-${Date.now()}`, document_path: docxPath, output_path: outputPath, user_message: templateTask.instructions, template_task: templateTask }, { model: unusedTemplateModel, run_id: runId, event_log: eventLog, event_persistence: eventPersistence });
  const diagnostics = result.turnDiagnostics ?? result.state.diagnostics;
  const issues = diagnostics.filter((entry) => typeof entry.error_code === "string");
  const artifactPath = result.artifacts.output_docx_path;
  const validation = result.state.docx_validation_report;
  const artifact = artifactPath ? { kind: "docx" as const, path: artifactPath } : undefined;
  const runtimeOutcome = buildRuntimeOutcome({ summary: result.reply, diagnostics, artifact });
  return {
    run_id: result.run_id,
    runId: result.run_id,
    events: result.runtime_events,
    runtimeEvents: result.runtime_events,
    status: legacyTemplateStatusFromOutcome(runtimeOutcome.status, artifactPath, issues),
    template_meta: config.template_meta ?? { id: path.basename(templatePath, path.extname(templatePath)), name: path.basename(templatePath), version: "1.0", schema_version: "2.0" },
    stage_timings_ms: {},
    observation_summary: {
      document_meta: result.state.document_bundle?.document_ast.documentMeta ?? {},
      paragraph_count: result.state.document_bundle?.document_ast.documentMeta.totalParagraphs ?? 0,
      classifiable_paragraphs: result.state.template_projection?.paragraphs ?? [],
      evidence_summary: { table_count: result.state.document_bundle?.document_ast.documentMeta.totalTables ?? 0, image_count: result.state.document_bundle?.document_ast.documentMeta.totalImages ?? 0, seal_detection: { supported: false, detected: false } }
    },
    classification_result: { template_id: String(config.template_meta?.id ?? path.basename(templatePath)), matches: [], unmatched_paragraph_ids: [], conflicts: [], semantic_tags: result.state.semantic_tags },
    validation_result: { passed: Boolean(validation?.valid) && issues.length === 0, issues },
    warnings: validation?.warnings ?? [],
    execution_plan: [templateTask.tool_input],
    patch_plan: result.state.docx_patch_ledger,
    write_plan: [templateTask.tool_input],
    diagnostics,
    validation,
    runtimeOutcome,
    ...(artifact ? { artifact } : {}),
    execution_result: { applied: Boolean(artifactPath), ...(artifactPath ? { output_docx_path: artifactPath } : {}), change_summary: result.reply, artifacts: { patch_set_count: result.state.docx_patch_ledger.length, write_operation_count: result.state.mutation_revision, materialized: Boolean(artifactPath), ...(artifactPath ? { output_docx_path: artifactPath } : {}) }, issues }
  };
  } finally { eventLog?.close(); }
}

function replayTemplateEvents(rawInput: Record<string, unknown>): Record<string, unknown> {
  const runId = requiredString(rawInput.runId, "runId");
  const log = new RuntimeEventLog(typeof rawInput.eventDbPath === "string" ? rawInput.eventDbPath : undefined);
  try { return { runId, events: log.replay(runId, typeof rawInput.afterSeq === "number" ? rawInput.afterSeq : -1, typeof rawInput.threadId === "string" ? rawInput.threadId : undefined) }; }
  finally { log.close(); }
}

export function legacyTemplateStatusFromOutcome(
  status: "completed" | "failed" | "skipped",
  artifactPath: string | undefined,
  issues: unknown[]
): "executed" | "failed" | "not_applied" {
  if (status === "failed") return "failed";
  if (status === "skipped") return "not_applied";
  return artifactPath ? "executed" : issues.length ? "failed" : "not_applied";
}

function toTemplateTask(config: TemplateConfig, templatePath: string): TemplateTaskPayload {
  const graphTask = config.graph_task;
  const templateId = String(config.template_meta?.id ?? path.basename(templatePath, path.extname(templatePath)));
  if (isRecord(graphTask) && isRecord(graphTask.tool_input)) {
    return { template_id: templateId, instructions: typeof graphTask.instructions === "string" && graphTask.instructions.trim() ? graphTask.instructions.trim() : "应用文档模板", tool_input: graphTask.tool_input as unknown as WriteToolInput };
  }
  const pageLayout = readLegacyPageLayout(config.patch_blocks);
  if (pageLayout) {
    return {
      template_id: templateId,
      instructions: `应用模板 ${templateId} 的页面布局`,
      tool_input: {
        request_id: `${templateId}:page-layout`,
        operation: "set_page_layout",
        target: { kind: "patch_targets", patch_target_ids: ["target:document:section:0"], patch_part_paths: ["word/document.xml"] },
        payload: pageLayout
      }
    };
  }
  throw templateError("E_TEMPLATE_GRAPH_TASK_REQUIRED", "template config must define graph_task.tool_input or a document page-layout patch block");
}

function readLegacyPageLayout(value: unknown): Record<string, unknown> | undefined {
  if (!Array.isArray(value)) return undefined;
  for (const block of value) {
    if (!isRecord(block) || block.semantic_key !== "document_page_layout" || !Array.isArray(block.operations)) continue;
    for (const operation of block.operations) {
      if (isRecord(operation) && operation.type === "set_section_layout" && isRecord(operation.section_layout)) {
        return operation.section_layout;
      }
    }
  }
  return undefined;
}

const unusedTemplateModel: RuntimeModelAdapter = { async invoke() { return new AIMessage("模板任务不应调用聊天模型。"); } };

export async function runTemplateCliWithDeps(args: string[], deps: TemplateCliDeps): Promise<number> {
  const inputPath = argument(args, "--input-json"); const outputPath = argument(args, "--output-json");
  if (!inputPath || !outputPath) return 2;
  try { const input = JSON.parse(await readFile(inputPath, "utf8")) as Record<string, unknown>; await writeFile(outputPath, JSON.stringify(await deps.runTemplate(input), null, 2), "utf8"); return 0; }
  catch (caught) {
    const error = caught instanceof AgentError ? caught : Object.assign(new AgentError({ code: "E_TEMPLATE_CLI_FAILED", message: String(caught), retryable: false }), isRecord(caught) ? caught : {});
    const payload: Record<string, unknown> = { error: { code: error.code, message: error.message, retryable: error.retryable } };
    for (const key of ["stage", "stage_timings_ms"] as const) { const value = (error as unknown as Record<string, unknown>)[key]; if (value !== undefined) (payload.error as Record<string, unknown>)[key] = value; }
    await writeFile(outputPath, JSON.stringify(payload, null, 2), "utf8"); return 1;
  }
}

function argument(args: string[], name: string): string | undefined { const index = args.indexOf(name); return index >= 0 ? args[index + 1] : undefined; }
async function main(): Promise<void> {
  const inputPath = argument(process.argv.slice(2), "--input-json"); const outputPath = argument(process.argv.slice(2), "--output-json");
  if (!inputPath || !outputPath) { process.exitCode = 2; return; }
  try { const input = JSON.parse(await readFile(inputPath, "utf8")); await writeFile(outputPath, JSON.stringify(await runTemplateCliRequest(input), null, 2), "utf8"); }
  catch (caught) { const code = isRecord(caught) && typeof caught.code === "string" ? caught.code : "E_TEMPLATE_CLI_FAILED"; await writeFile(outputPath, JSON.stringify({ error: { code, message: caught instanceof Error ? caught.message : String(caught), retryable: false } }, null, 2), "utf8").catch(() => undefined); process.exitCode = 1; }
}
function requiredString(value: unknown, name: string): string { if (typeof value !== "string" || !value.trim()) throw templateError("E_TEMPLATE_INPUT_INVALID", `${name} is required`); return value.trim(); }
function templateError(code: string, message: string): AgentError { return new AgentError({ code, message, retryable: false }); }
function defaultTemplateOutputPath(docxPath: string): string { const parsed = path.parse(docxPath); return path.join(parsed.dir, `${parsed.name}.template-output${parsed.ext || ".docx"}`); }
function isRecord(value: unknown): value is Record<string, unknown> { return typeof value === "object" && value !== null && !Array.isArray(value); }
const invokedPath = process.argv[1] ? path.resolve(process.argv[1]) : "";
if (invokedPath && invokedPath === fileURLToPath(import.meta.url)) void main();
