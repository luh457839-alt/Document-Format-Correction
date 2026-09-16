import { describe, expect, it } from "vitest";
import { buildRuntimeOutcome } from "../runtime/runtime-outcome.js";

describe("runtime outcome", () => {
  it("does not fail a successful run when event persistence only emits a warning", () => {
    const outcome = buildRuntimeOutcome({
      summary: "完成",
      diagnostics: [{
        stage: "runtime_event",
        severity: "warning",
        error_code: "E_RUNTIME_EVENT_PERSISTENCE",
        message: "event database unavailable"
      }],
      artifact: { kind: "docx", path: "output.docx" }
    });

    expect(outcome.status).toBe("completed");
  });

  it("keeps operational errors blocking even when an artifact exists", () => {
    const outcome = buildRuntimeOutcome({
      diagnostics: [{ stage: "materialize", error_code: "E_DOCX_VALIDATION_FAILED" }],
      artifact: { kind: "docx", path: "output.docx" }
    });

    expect(outcome.status).toBe("failed");
  });
});
