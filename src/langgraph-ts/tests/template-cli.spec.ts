import { afterEach, describe, expect, it } from "vitest";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { AgentError } from "../core/errors.js";
import { legacyTemplateStatusFromOutcome, runTemplateCliRequest, runTemplateCliWithDeps } from "../runtime/template-cli.js";
import { writePhaseOneFixtureDocx } from "./test-fixtures.js";
import { RuntimeEventLog } from "../runtime/event-log.js";
import { parseDocumentBundle } from "../document-core/parse-document-bundle.js";

const tempDirs: string[] = [];

async function makeTempDir(): Promise<string> {
  const dir = await mkdtemp(path.join(os.tmpdir(), "template-cli-"));
  tempDirs.push(dir);
  return dir;
}

afterEach(async () => {
  await Promise.all(tempDirs.splice(0).map((dir) => rm(dir, { recursive: true, force: true })));
});

describe("template CLI", () => {
  it("replays persisted runtime events without requiring a template input", async () => {
    const dir = await mkdtemp(path.join(os.tmpdir(), "template-replay-"));
    tempDirs.push(dir);
    const eventDbPath = path.join(dir, "events.sqlite");
    const log = new RuntimeEventLog(eventDbPath);
    log.append({ schema_version: 1, event_id: "template-replay-event", run_id: "template-replay-run", thread_id: "template-thread", seq: 0, occurred_at: new Date().toISOString(), type: "run.completed", source: "test", payload: {} });
    log.close();
    const result = await runTemplateCliRequest({ type: "replay_events", runId: "template-replay-run", eventDbPath });
    expect(result).toMatchObject({ runId: "template-replay-run", events: [expect.objectContaining({ type: "run.completed" })] });
  });
  it("projects a failed canonical outcome to the legacy status even when an artifact exists", () => {
    expect(legacyTemplateStatusFromOutcome("failed", "/tmp/output.docx", [])).toBe("failed");
  });

  it("writes a complete template run report with stable bridge fields", async () => {
    const dir = await makeTempDir();
    const inputPath = path.join(dir, "input.json");
    const outputPath = path.join(dir, "output.json");

    await writeFile(
      inputPath,
      JSON.stringify({ docxPath: "D:/docs/sample.docx", templatePath: "D:/docs/template.json", debug: true }),
      "utf8"
    );

    const code = await runTemplateCliWithDeps(["--input-json", inputPath, "--output-json", outputPath], {
      runTemplate: async () => ({
        status: "executed",
        template_meta: { id: "official_doc_body", name: "公文正文模板", version: "1.0.0", schema_version: "2.0" },
        stage_timings_ms: {
          observation_ms: 1,
          classification_request_ms: 2,
          refinement_ms: 3,
          validation_ms: 4,
          execution_ms: 5
        },
        observation_summary: {
          document_meta: { total_paragraphs: 1, total_tables: 0 },
          paragraph_count: 1,
          classifiable_paragraphs: [],
          evidence_summary: { table_count: 0, image_count: 0, seal_detection: { supported: false, detected: false } }
        },
        classification_result: {
          template_id: "official_doc_body",
          matches: [],
          unmatched_paragraph_ids: [],
          conflicts: [],
          overall_confidence: 1
        },
        validation_result: { passed: true, issues: [] },
        warnings: [],
        execution_plan: [],
        patch_plan: [],
        write_plan: [],
        execution_result: {
          applied: true,
          output_docx_path: "D:/docs/sample.template-output.docx",
          change_summary: "0 change(s) applied",
          artifacts: {
            patch_set_count: 0,
            patch_target_count: 0,
            patch_part_paths: [],
            write_operation_count: 0,
            executed_step_count: 0,
            materialized: true,
            output_docx_path: "D:/docs/sample.template-output.docx"
          },
          issues: []
        }
      })
    });

    expect(code).toBe(0);
    const output = JSON.parse(await readFile(outputPath, "utf8")) as Record<string, unknown>;
    expect(Object.keys(output)).toEqual([
      "status",
      "template_meta",
      "stage_timings_ms",
      "observation_summary",
      "classification_result",
      "validation_result",
      "warnings",
      "execution_plan",
      "patch_plan",
      "write_plan",
      "execution_result"
    ]);
    expect(output).toMatchObject({
      status: "executed",
      template_meta: { id: "official_doc_body" },
      execution_result: { applied: true, output_docx_path: "D:/docs/sample.template-output.docx" }
    });
  });

  it("writes structured stage errors for failed template runs", async () => {
    const dir = await makeTempDir();
    const inputPath = path.join(dir, "input.json");
    const outputPath = path.join(dir, "output.json");
    const stageTimings = { observation_ms: 10, classification_request_ms: 20 };

    await writeFile(inputPath, JSON.stringify({ docxPath: "D:/docs/sample.docx", templatePath: "D:/docs/template.json" }), "utf8");

    const code = await runTemplateCliWithDeps(["--input-json", inputPath, "--output-json", outputPath], {
      runTemplate: async () => {
        const error = new AgentError({
          code: "E_TEMPLATE_CLASSIFICATION_FAILED",
          message: "classification failed",
          retryable: true
        });
        Object.assign(error, { stage: "classification", stage_timings_ms: stageTimings });
        throw error;
      }
    });

    expect(code).toBe(1);
    const output = JSON.parse(await readFile(outputPath, "utf8")) as {
      error?: { code?: string; message?: string; retryable?: boolean; stage?: string; stage_timings_ms?: unknown };
    };
    expect(output.error).toEqual({
      code: "E_TEMPLATE_CLASSIFICATION_FAILED",
      message: "classification failed",
      retryable: true,
      stage: "classification",
      stage_timings_ms: stageTimings
    });
  });

  it("converts a template graph task and materializes through the shared kernel", async () => {
    const dir = await makeTempDir();
    const docxPath = path.join(dir, "input.docx");
    const templatePath = path.join(dir, "template.json");
    await writePhaseOneFixtureDocx(docxPath);
    const bundle = await parseDocumentBundle({ docxPath, mediaDir: path.join(dir, "media") });
    const target = bundle.document_ast.patchTargets.find((entry) => entry.target_kind === "inline");
    if (!target) throw new Error("fixture has no inline patch target");
    await writeFile(templatePath, JSON.stringify({
      template_meta: { id: "kernel-template", name: "Kernel template", version: "1.0", schema_version: "2.0" },
      graph_task: {
        instructions: "更新正文",
        tool_input: {
          request_id: "template-kernel-write",
          operation: "set_text",
          target: { kind: "patch_targets", patch_target_ids: [target.id], patch_part_paths: [target.part_path] },
          payload: { value: "Template kernel 输出" }
        }
      }
    }), "utf8");

    const report = await runTemplateCliRequest({ docxPath, templatePath });
    expect(report).toMatchObject({
      status: "executed",
      template_meta: { id: "kernel-template" },
      validation_result: { passed: true },
      diagnostics: expect.any(Array),
      validation: { valid: true },
      artifact: { kind: "docx", path: expect.stringContaining(".docx") },
      runtimeOutcome: { status: "completed", artifact: { kind: "docx" } },
      execution_result: { applied: true, output_docx_path: expect.stringContaining(".docx") }
    });
  });
});
