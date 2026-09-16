import { access, mkdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { inspectDocx } from "./inspection.js";
import { kernelError, loadDocxPackage, sha256 } from "./package-reader.js";
import { applyPatchSets } from "./patch-engine.js";
import { validateDocx } from "./validator.js";
import type { DocxMutationResult, DocxTransactionInput } from "./types.js";

export async function applyDocxTransaction(input: DocxTransactionInput): Promise<DocxMutationResult> {
  const sourcePath = path.resolve(input.sourcePath);
  const outputPath = path.resolve(input.outputPath);
  if (sourcePath === outputPath) {
    return { ok: false, error: kernelError("E_DOCX_IN_PLACE_WRITE_FORBIDDEN", "Source and output paths must differ.") };
  }
  try {
    await access(outputPath);
    return { ok: false, error: kernelError("E_DOCX_OUTPUT_EXISTS", "Output path already exists.") };
  } catch {
    // A missing output is required before the transaction starts.
  }

  let sourceInspection;
  try {
    sourceInspection = await inspectDocx({ sourcePath });
  } catch (caught) {
    return {
      ok: false,
      error: typeof caught === "object" && caught && "code" in caught
        ? caught as { code: string; message: string }
        : kernelError("E_DOCX_PACKAGE_INVALID", String(caught))
    };
  }
  if (input.sourceSha256 && input.sourceSha256 !== sourceInspection.handle.sourceSha256) {
    return { ok: false, error: kernelError("E_DOCX_SOURCE_CHANGED", "Source DOCX hash no longer matches the transaction handle.") };
  }

  const tempPath = `${outputPath}.${process.pid}.${Date.now()}.tmp`;
  try {
    await mkdir(path.dirname(outputPath), { recursive: true });
    const sourceBytes = await readFile(sourcePath);
    if (sha256(sourceBytes) !== sourceInspection.handle.sourceSha256) {
      return { ok: false, error: kernelError("E_DOCX_SOURCE_CHANGED", "Source DOCX changed during transaction.") };
    }

    const { zip } = await loadDocxPackage(sourcePath);
    const patchResult = await applyPatchSets(zip, input.patchSets);
    if (!patchResult.ok) return patchResult;
    const operationCount = input.patchSets.reduce((count, set) => count + (set.operations?.length ?? 0), 0);
    if (operationCount > 0 && patchResult.changedPartPaths.length === 0) {
      return { ok: false, error: kernelError("E_DOCX_VALIDATION_FAILED", "Transaction did not change any package part.") };
    }

    const outputBytes = operationCount > 0
      ? await zip.generateAsync({ type: "nodebuffer" })
      : sourceBytes;
    await writeFile(tempPath, outputBytes);
    const validation = await validateDocx({ sourcePath: tempPath });
    if (!validation.valid) {
      return {
        ok: false,
        error: kernelError("E_DOCX_VALIDATION_FAILED", "Materialized DOCX failed validation."),
        validation
      };
    }

    const authoritative = await inspectDocx({ sourcePath: tempPath });
    const sourceParts = new Map(sourceInspection.handle.manifest.map((part) => [part.path, part]));
    const outputParts = new Map(authoritative.handle.manifest.map((part) => [part.path, part]));
    if (sourceParts.size !== outputParts.size || Array.from(sourceParts).some(([partPath, sourcePart]) => {
      const outputPart = outputParts.get(partPath);
      return !outputPart || (!patchResult.changedPartPaths.includes(partPath) && outputPart.sha256 !== sourcePart.sha256);
    })) {
      return {
        ok: false,
        error: kernelError("E_DOCX_VALIDATION_FAILED", "Materialization changed an untouched package part."),
        validation
      };
    }
    if (patchResult.changedPartPaths.some((partPath) => outputParts.get(partPath)?.sha256 === sourceParts.get(partPath)?.sha256)) {
      return {
        ok: false,
        error: kernelError("E_DOCX_VALIDATION_FAILED", "Materialized patch had no authoritative effect."),
        validation
      };
    }
    if (sha256(await readFile(sourcePath)) !== sourceInspection.handle.sourceSha256) {
      return { ok: false, error: kernelError("E_DOCX_SOURCE_CHANGED", "Source DOCX changed before commit.") };
    }

    await rename(tempPath, outputPath);
    return {
      ok: true,
      outputPath,
      outputSha256: sha256(await readFile(outputPath)),
      changedPartPaths: patchResult.changedPartPaths,
      validation
    };
  } catch (caught) {
    return { ok: false, error: kernelError("E_DOCX_ATOMIC_COMMIT_FAILED", String(caught)) };
  } finally {
    await rm(tempPath, { force: true }).catch(() => undefined);
  }
}
