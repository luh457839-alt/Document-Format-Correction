import { readFile } from "node:fs/promises";
import path from "node:path";
import { loadDocxPackage, sha256 } from "./package-reader.js";
import { validateDocx } from "./validator.js";
import type { DocxInspection } from "./types.js";

export async function inspectDocx(input: { sourcePath: string }): Promise<DocxInspection> {
  const sourcePath = path.resolve(input.sourcePath);
  const { manifest } = await loadDocxPackage(sourcePath);
  return {
    handle: { sourcePath, sourceSha256: sha256(await readFile(sourcePath)), manifest },
    validation: await validateDocx({ sourcePath })
  };
}
