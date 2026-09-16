import { describe, expect, it } from "vitest";
import {
  expectControlledRealModelOutcome,
  expectRealModelOutputAndStages,
  hasLocalModelToolCompatibilitySignal
} from "./real-model-test-helpers.js";
import type { RunResult } from "../runtime/contracts.js";

describe("real model acceptance classification", () => {
  it("treats provider protocol failures as controlled network outcomes", () => {
    const result = {
      artifacts: {},
      reply: "provider_protocol_error: endpoint timed out",
      state: {
        diagnostics: [
          {
            stage: "provider_adapter",
            provider_diagnostic_kind: "provider_protocol_error",
            error_code: "provider_protocol_error",
            message: "endpoint timed out"
          }
        ]
      }
    } as unknown as RunResult;

    expect(() => expectControlledRealModelOutcome(result, ["provider_protocol_error"])).not.toThrow();
  });

  it("accepts provider_unavailable diagnostics without adding an ad hoc test signal", () => {
    const result = {
      artifacts: {},
      reply: "provider unavailable",
      state: {
        diagnostics: [
          {
            stage: "provider_preflight",
            provider_diagnostic_kind: "provider_unavailable",
            message: "connection refused"
          }
        ]
      }
    } as unknown as RunResult;

    expect(() => expectControlledRealModelOutcome(result, [])).not.toThrow();
  });

  it("recognizes local tool compatibility diagnostics beyond provider_tool_args_invalid", () => {
    const result = {
      artifacts: {},
      reply: "tool payload rejected",
      state: {
        diagnostics: [
          {
            stage: "write_tool",
            error_code: "E_INVALID_OPERATION_PAYLOAD",
            message: "operation payload is not compatible"
          }
        ]
      }
    } as unknown as RunResult;

    expect(hasLocalModelToolCompatibilitySignal(result)).toBe(true);
  });

  it("accepts a validated kernel artifact without a legacy reconcile success diagnostic", () => {
    const result = {
      artifacts: { output_docx_path: "C:\\artifacts\\output.docx" },
      reply: "written",
      state: {
        diagnostics: [
          { stage: "write_tool", executed: true },
          {
            stage: "materialize",
            validation: { valid: true, errors: [] }
          }
        ]
      }
    } as unknown as RunResult;

    expect(() => expectRealModelOutputAndStages(result)).not.toThrow();
  });
});
