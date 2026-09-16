import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import {
  createRealDocxFixture,
  getRealDocxSample,
  normalizeOpenAICompatibleWriteToolInputForSmoke,
  type OpenAICompatibleModelResult
} from "./real-docx-fixtures.js";
import { prepareRealModelFromEnv, type RealModelSetup } from "./real-model-runtime.js";
import {
  debugRealModelResult,
  debugRealModelPreflight,
  expectControlledRealModelOutcome,
  expectLocalModelOutcome,
  expectNoReasoningCompatibilityRegression,
  expectRealModelOutputAndStages
} from "./real-model-test-helpers.js";
import { runDocumentAgentGraph } from "../runtime/graph.js";
import { parseWriteToolInput } from "../tooling/schema.js";

const cleanups: Array<() => Promise<void>> = [];

afterEach(async () => {
  await Promise.all(cleanups.splice(0).map((cleanup) => cleanup()));
});

const describeRealModel = process.env.DFC_RUN_REAL_MODEL_TESTS === "1" ? describe : describe.skip;
const REAL_MODEL_TEST_TIMEOUT_MS = 400_000;

describeRealModel("real model smoke", () => {
  let maybeModel: OpenAICompatibleModelResult = { reason: "real model preflight not run" };
  let modelSetup: RealModelSetup | undefined;

  const isLocalModelRun = (): boolean => {
    const baseUrl = modelSetup?.preflight?.base_url ?? "";
    try {
      const hostname = new URL(baseUrl).hostname.toLowerCase();
      return hostname === "127.0.0.1" || hostname === "localhost" || hostname === "::1";
    } catch {
      return false;
    }
  };

  beforeAll(async () => {
    modelSetup = await prepareRealModelFromEnv();
    if (modelSetup.preflight) debugRealModelPreflight("real-model-smoke", modelSetup.preflight);
    maybeModel = modelSetup.model
      ? { model: modelSetup.model }
      : { reason: modelSetup.reason ?? "provider endpoint preflight failed" };
  }, REAL_MODEL_TEST_TIMEOUT_MS);

  afterAll(async () => {
    await modelSetup?.cleanup();
  });

  it("normalizes DeepSeek-style write args into current write tool contract", async () => {
    const standardFixture = await createRealDocxFixture(getRealDocxSample("standard"));
    const styleFixture = await createRealDocxFixture(getRealDocxSample("stylesNumbering"));
    const settingsFixture = await createRealDocxFixture(getRealDocxSample("settings"));
    cleanups.push(() => standardFixture.cleanup());
    cleanups.push(() => styleFixture.cleanup());
    cleanups.push(() => settingsFixture.cleanup());

    const normalizedText = await normalizeOpenAICompatibleWriteToolInputForSmoke(
      {
        request_id: "doc_fix_001",
        operation: "update",
        target: {
          type: "paragraph",
          index: 0
        },
        payload: {
          content: "真实模型冒烟测试已写入"
        },
        idempotency_key: "fix_first_para_001"
      },
      { document_path: standardFixture.docxPath }
    );
    expect(parseWriteToolInput(normalizedText)).toEqual(normalizedText);
    expect(normalizedText.operation).toBe("set_text");
    expect(normalizedText.target.kind).toBe("selector");
    if (normalizedText.target.kind !== "selector" || normalizedText.target.selector.scope !== "paragraph_ids") {
      throw new Error("expected paragraph_ids selector");
    }
    expect(normalizedText.target.selector.paragraphIds).toHaveLength(1);
    expect(normalizedText.payload).toEqual({ value: "真实模型冒烟测试已写入" });

    const normalizedStyle = await normalizeOpenAICompatibleWriteToolInputForSmoke(
      {
        request_id: "fix-heading-font",
        operation: "set_font",
        target: "all paragraph with style \"heading 2\"",
        payload: {
          font: "Arial",
          preserve_regen: true
        }
      },
      { document_path: styleFixture.docxPath }
    );
    expect(parseWriteToolInput(normalizedStyle)).toEqual(normalizedStyle);
    expect(normalizedStyle.operation).toBe("set_font");
    expect(normalizedStyle.target).toEqual({
      kind: "selector",
      selector: {
        scope: "heading",
        headingLevel: 2
      }
    });
    expect(normalizedStyle.payload).toEqual({ font_name: "Arial" });

    const normalizedSettings = await normalizeOpenAICompatibleWriteToolInputForSmoke(
      {
        request_id: "req-001",
        operation: "set_page_layout",
        target: {
          kind: "document",
          selectors: {
            all: true
          }
        },
        payload: {
          paper_size: "A4"
        }
      },
      { document_path: settingsFixture.docxPath }
    );
    expect(parseWriteToolInput(normalizedSettings)).toEqual(normalizedSettings);
    expect(normalizedSettings.target).toEqual({
      kind: "patch_targets",
      patch_target_ids: ["target:document:section:0"],
      patch_part_paths: ["word/document.xml"]
    });
    expect(normalizedSettings.payload).toEqual({ paper_size: "A4" });
  });

  it("keeps constrained semantic selector payloads in the current contract", async () => {
    const styleFixture = await createRealDocxFixture(getRealDocxSample("stylesNumbering"));
    cleanups.push(() => styleFixture.cleanup());

    const normalizedSemantic = await normalizeOpenAICompatibleWriteToolInputForSmoke(
      {
        request_id: "semantic-sync-001",
        operation: "set_font",
        target: {
          kind: "semantic_selector",
          semantic: "title_like_paragraphs"
        },
        payload: {
          baseline_from_semantic: "body_like_paragraphs",
          sync_fields: ["font_name", "font_size_pt"]
        }
      },
      { document_path: styleFixture.docxPath }
    );

    expect(parseWriteToolInput(normalizedSemantic)).toEqual(normalizedSemantic);
    expect(normalizedSemantic.target).toEqual({
      kind: "semantic_selector",
      semantic: "title_like_paragraphs"
    });
    expect(normalizedSemantic.payload).toEqual({
      baseline_from_semantic: "body_like_paragraphs",
      sync_fields: ["font_name", "font_size_pt"]
    });
  });

  it("normalizes constrained semantic heading payloads into the current contract", async () => {
    const styleFixture = await createRealDocxFixture(getRealDocxSample("stylesNumbering"));
    cleanups.push(() => styleFixture.cleanup());

    const normalizedSemantic = await normalizeOpenAICompatibleWriteToolInputForSmoke(
      {
        request_id: "semantic-heading-001",
        operation: "set_alignment",
        target: {
          kind: "semantic_selector",
          semantic: "semantic_heading"
        },
        payload: {
          baseline_from_semantic: "body_like_paragraphs",
          sync_fields: ["paragraph_alignment", "line_spacing"]
        }
      },
      { document_path: styleFixture.docxPath }
    );

    expect(parseWriteToolInput(normalizedSemantic)).toEqual(normalizedSemantic);
    expect(normalizedSemantic.target).toEqual({
      kind: "semantic_selector",
      semantic: "semantic_heading"
    });
    expect(normalizedSemantic.payload).toEqual({
      baseline_from_semantic: "body_like_paragraphs",
      sync_fields: ["paragraph_alignment", "line_spacing"]
    });
  });

  it("returns tool calls and materializes DOCX for 标准正文样本", async ({ skip }) => {
    if (!maybeModel.model) {
      skip(maybeModel.reason);
    }
    const fixture = await createRealDocxFixture(getRealDocxSample("standard"));
    cleanups.push(() => fixture.cleanup());

    const result = await runDocumentAgentGraph({
      thread_id: "real-model-standard",
      document_path: fixture.docxPath,
      output_path: fixture.outputPath("real-model-standard"),
      user_message: "把第一段正文改成“真实模型冒烟测试已写入”。"
    }, {
      model: maybeModel.model
    });
    debugRealModelResult("real-model-standard", result);

    if (isLocalModelRun() && !result.artifacts.output_docx_path) {
      expectLocalModelOutcome(result);
    } else if (result.artifacts.output_docx_path) {
      expectRealModelOutputAndStages(result);
      expect(result.state.diagnostics.some((entry) => entry.stage === "write_tool" && entry.executed === true)).toBe(true);
      expectNoReasoningCompatibilityRegression(result);
    } else {
      expectControlledRealModelOutcome(result, [
        "E_GRAPH_RECURSION_LIMIT",
        "provider_read_loop_exhausted"
      ]);
    }
  }, REAL_MODEL_TEST_TIMEOUT_MS);

  it("works for style-oriented instruction on 样式与编号差异样本", async ({ skip }) => {
    if (!maybeModel.model) {
      skip(maybeModel.reason);
    }
    const fixture = await createRealDocxFixture(getRealDocxSample("stylesNumbering"));
    cleanups.push(() => fixture.cleanup());

    const result = await runDocumentAgentGraph({
      thread_id: "real-model-style",
      document_path: fixture.docxPath,
      output_path: fixture.outputPath("real-model-style"),
      user_message: "把二级标题字体改成 Arial，并保持文档可重新生成。"
    }, {
      model: maybeModel.model
    });
    debugRealModelResult("real-model-style", result);

    if (isLocalModelRun() && !result.artifacts.output_docx_path) {
      expectLocalModelOutcome(result);
    } else {
      expectRealModelOutputAndStages(result);
      expect(result.state.diagnostics.some((entry) => entry.stage === "write_tool")).toBe(true);
      expectNoReasoningCompatibilityRegression(result);
    }
  }, REAL_MODEL_TEST_TIMEOUT_MS);

  it("reaches validated materialization for settings request on settings敏感样本", async ({ skip }) => {
    if (!maybeModel.model) {
      skip(maybeModel.reason);
    }
    const fixture = await createRealDocxFixture(getRealDocxSample("settings"));
    cleanups.push(() => fixture.cleanup());

    const result = await runDocumentAgentGraph({
      thread_id: "real-model-settings",
      document_path: fixture.docxPath,
      output_path: fixture.outputPath("real-model-settings"),
      user_message: "把页面设置调整为 A4 并更新 settings。"
    }, {
      model: maybeModel.model
    });
    debugRealModelResult("real-model-settings", result);

    if (isLocalModelRun() && !result.artifacts.output_docx_path) {
      expectLocalModelOutcome(result);
    } else if (result.artifacts.output_docx_path) {
      expectRealModelOutputAndStages(result);
      expectNoReasoningCompatibilityRegression(result);
    } else {
      expectControlledRealModelOutcome(result, [
        "E_OPERATION_TARGET_INCOMPATIBLE",
        "provider_tool_args_unmappable",
        "set_settings_flag requires explicit settings patch targets",
        "set_settings_flag requires settings"
      ]);
    }
  }, REAL_MODEL_TEST_TIMEOUT_MS);
});
