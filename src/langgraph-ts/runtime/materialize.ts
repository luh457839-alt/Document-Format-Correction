import type { ParsedDocumentBundle } from "../contracts/document-contracts.js";
import type { RuntimeArtifactRef, RuntimeDiagnostic } from "./contracts.js";
import { applyDocxTransaction, inspectDocx } from "../document-kernel/index.js";

/** Compatibility entry point; production graph writes use the kernel directly. */
export async function materializeBundle(bundle: ParsedDocumentBundle, outputPath: string): Promise<{ artifact: RuntimeArtifactRef; diagnostics: RuntimeDiagnostic[] }> {
  const inspection = await inspectDocx({ sourcePath: bundle.source.docxPath });
  const result = await applyDocxTransaction({ sourcePath: inspection.handle.sourcePath, sourceSha256: inspection.handle.sourceSha256, outputPath, patchSets: [] });
  if (!result.ok) throw new Error(`${result.error.code}: ${result.error.message}`);
  return { artifact: { kind: "docx", path: result.outputPath }, diagnostics: [{ stage: "materialize", output_path: result.outputPath, changed_part_paths: result.changedPartPaths, validation: result.validation }] };
}
