import type { RuntimeArtifactRef, RuntimeDiagnostic, RuntimeOutcome } from "./contracts.js";

export function buildRuntimeOutcome(args: {
  summary?: string;
  diagnostics: RuntimeDiagnostic[];
  artifact?: RuntimeArtifactRef;
}): RuntimeOutcome {
  const hasBlockingError = args.diagnostics.some((diagnostic) => {
    const severity = diagnostic.severity;
    const outcome = diagnostic.outcome;
    if (severity === "warning" || outcome === "warning") return false;
    const code = typeof diagnostic.error_code === "string" ? diagnostic.error_code : "";
    return Boolean(code) && code !== "E_PATCH_NO_EFFECT";
  });
  const hasNoEffect = args.diagnostics.some((diagnostic) => diagnostic.error_code === "E_PATCH_NO_EFFECT");
  const status = hasBlockingError || (hasNoEffect && !args.artifact) ? "failed" : "completed";
  return {
    status,
    ...(args.summary ? { summary: args.summary } : {}),
    diagnostics: args.diagnostics,
    ...(args.artifact ? { artifact: args.artifact } : {})
  };
}
