import { parseDocxToState } from "./legacy-docx-parser.js";
import { mapLegacyStateToBundle } from "./mappers.js";
import type { ParsedDocumentBundle } from "../contracts/document-contracts.js";

export async function parseDocumentBundle(input: { docxPath: string; mediaDir?: string }): Promise<ParsedDocumentBundle> {
  const state = await parseDocxToState({
    docxPath: input.docxPath,
    mediaDir: input.mediaDir,
    allowFallback: false
  });
  return mapLegacyStateToBundle(state, input.docxPath);
}
