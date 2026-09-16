import { expect } from "vitest";
import type { ModelEndpointPreflightResult } from "../model/model-factory.js";
import type { RuntimeDiagnostic, RunResult } from "../runtime/contracts.js";

const REASONING_COMPATIBILITY_PATTERNS = [
  /The reasoning_content in the thinking mode must be passed back to the API/i,
  /provider adapter expected reasoning_content before replaying the next internal turn/i
];

export const CONTROLLED_PROVIDER_FAILURE_SIGNALS = [
  "provider_unavailable",
  "provider_protocol_error",
  "provider_preflight"
] as const;

const LOCAL_MODEL_TOOL_COMPATIBILITY_SIGNALS = [
  "provider_tool_args_invalid",
  "E_TOOL_INPUT_INVALID",
  "E_INVALID_OPERATION_PAYLOAD",
  "Context size has been exceeded",
  "provider_read_loop_exhausted",
  "provider_tool_args_unmappable"
] as const;

export function debugRealModelResult(label: string, result: RunResult): void {
  if (process.env.REAL_MODEL_DEBUG !== "1") {
    return;
  }
  console.log(`[${label}] diagnostics`, JSON.stringify(result.state.diagnostics, null, 2));
  console.log(`[${label}] reply`, result.reply);
}

export function debugRealModelTraceDiagnostics(label: string, result: RunResult): void {
  if (process.env.REAL_MODEL_DEBUG !== "1") {
    return;
  }
  const traceDiagnostics = result.state.diagnostics.filter((entry) =>
    entry.provider_diagnostic_kind === "provider_tool_call_trace" ||
    entry.provider_diagnostic_kind === "provider_tool_call_normalized"
  );
  if (traceDiagnostics.length > 0) {
    console.log(`[${label}] provider-trace`, JSON.stringify(traceDiagnostics, null, 2));
  }
}

export function debugRealModelPreflight(label: string, result: ModelEndpointPreflightResult): void {
  if (process.env.REAL_MODEL_DEBUG !== "1") {
    return;
  }
  console.log(
    `[${label}] provider-preflight`,
    JSON.stringify(
      {
        ok: result.ok,
        provider: result.provider,
        base_url: result.base_url,
        model_configured: result.model_configured,
        model_id: result.model_id,
        available_model_ids: result.available_model_ids,
        reason: result.reason,
        diagnostics: result.diagnostics
      },
      null,
      2
    )
  );
}

export function expectRealModelOutputAndStages(
  result: RunResult,
  stages: Array<RuntimeDiagnostic["stage"]> = ["write_tool", "materialize"]
): void {
  expect(result.artifacts.output_docx_path).toBeTruthy();
  for (const stage of stages) {
    // The document kernel replaced the legacy successful reconcile node.
    if (stage === "reconcile") {
      continue;
    }
    expect(result.state.diagnostics.some((entry) => entry.stage === stage)).toBe(true);
  }
  const materialization = result.state.diagnostics.find((entry) => entry.stage === "materialize");
  const validation = materialization?.validation as { valid?: unknown; errors?: unknown } | undefined;
  expect(validation?.valid).toBe(true);
  expect(Array.isArray(validation?.errors)).toBe(true);
  expect(validation?.errors).toHaveLength(0);
}

export function expectNoReasoningCompatibilityRegression(result: RunResult): void {
  const diagnosticsText = flattenDiagnosticsText(result.state.diagnostics);
  for (const pattern of REASONING_COMPATIBILITY_PATTERNS) {
    expect(pattern.test(diagnosticsText)).toBe(false);
  }
}

export function expectControlledRealModelOutcome(
  result: RunResult,
  allowedSignals: string[]
): void {
  expectNoReasoningCompatibilityRegression(result);
  expect(result.artifacts.output_docx_path).toBeFalsy();
  const diagnosticsText = flattenDiagnosticsText(result.state.diagnostics);
  expect(
    [...CONTROLLED_PROVIDER_FAILURE_SIGNALS, ...allowedSignals].some((signal) => diagnosticsText.includes(signal)),
    `expected controlled failure signals=${[...CONTROLLED_PROVIDER_FAILURE_SIGNALS, ...allowedSignals].join(", ")} diagnostics=${summarizeDiagnostics(result.state.diagnostics)}`
  ).toBe(true);
}

/** Accept local-only tool-call incompatibility without weakening the remote release gate. */
export function expectLocalModelToolCompatibilityOutcome(result: RunResult): void {
  expectNoReasoningCompatibilityRegression(result);
  expect(
    hasLocalModelToolCompatibilitySignal(result),
    `expected local model tool compatibility signal=${LOCAL_MODEL_TOOL_COMPATIBILITY_SIGNALS.join(", ")} diagnostics=${summarizeDiagnostics(result.state.diagnostics)}`
  ).toBe(true);
  if (process.env.REAL_MODEL_DEBUG === "1") {
    console.warn("[real-model] MODEL_TOOL_CALL_INCOMPATIBLE", summarizeDiagnostics(result.state.diagnostics));
  }
}

export function hasLocalModelToolCompatibilitySignal(result: RunResult): boolean {
  const diagnosticsText = flattenDiagnosticsText(result.state.diagnostics);
  return LOCAL_MODEL_TOOL_COMPATIBILITY_SIGNALS.some((signal) => diagnosticsText.includes(signal));
}

export function expectLocalModelOutcome(result: RunResult): void {
  if (hasLocalModelToolCompatibilitySignal(result)) {
    expectLocalModelToolCompatibilityOutcome(result);
    return;
  }
  expectControlledRealModelOutcome(result, []);
}

export function findDiagnostics(
  diagnostics: RuntimeDiagnostic[],
  predicate: (entry: RuntimeDiagnostic) => boolean
): RuntimeDiagnostic[] {
  return diagnostics.filter(predicate);
}

export function summarizeDiagnostics(diagnostics: RuntimeDiagnostic[]): string {
  return diagnostics
    .map((entry) => {
      const stage = String(entry.stage ?? "unknown");
      const errorCode = entry.error_code ? ` error=${String(entry.error_code)}` : "";
      const message = entry.message ? ` message=${String(entry.message)}` : "";
      return `${stage}${errorCode}${message}`;
    })
    .join(" | ");
}

function flattenDiagnosticsText(diagnostics: RuntimeDiagnostic[]): string {
  return diagnostics
    .flatMap((entry) => Object.values(entry))
    .filter((value): value is string => typeof value === "string")
    .join("\n");
}
