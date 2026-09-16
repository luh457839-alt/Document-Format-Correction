import { describe, expect, it } from "vitest";
import { inspectDocx } from "../document-kernel/inspection.js";
import { validateDocx } from "../document-kernel/validator.js";
import { applyDocxTransaction } from "../document-kernel/materializer.js";
import { writePhaseOneFixtureDocx } from "./test-fixtures.js";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

describe("document-kernel module boundaries", () => {
  it("exposes reader, validator, and materializer as independent entry points", async () => {
    const dir = await mkdtemp(path.join(os.tmpdir(), "kernel-modules-"));
    try {
      const sourcePath = path.join(dir, "source.docx");
      const outputPath = path.join(dir, "output.docx");
      await writePhaseOneFixtureDocx(sourcePath);
      const inspection = await inspectDocx({ sourcePath });
      expect(inspection.validation.valid).toBe(true);
      expect((await validateDocx({ sourcePath })).valid).toBe(true);
      const result = await applyDocxTransaction({ sourcePath, outputPath, patchSets: [] });
      expect(result.ok).toBe(true);
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  });

  it("keeps the public facade thin and implementations in their owning modules", async () => {
    const kernelRoot = path.resolve(import.meta.dirname, "../document-kernel");
    const indexSource = await readFile(path.join(kernelRoot, "index.ts"), "utf8");
    expect(indexSource).toBe([
      'export { inspectDocx } from "./inspection.js";',
      'export { applyDocxTransaction } from "./materializer.js";',
      'export { validateDocx } from "./validator.js";',
      ""
    ].join("\n"));
    for (const moduleName of ["package-reader.ts", "validator.ts", "patch-engine.ts", "materializer.ts"]) {
      const source = await readFile(path.join(kernelRoot, moduleName), "utf8");
      expect(source).not.toContain('from "./index.js"');
    }
  });

  it("does not retain the retired package snapshot field in active source or tests", async () => {
    const retiredField = ["package", "snapshot"].join("_");
    const root = path.resolve(import.meta.dirname, "..");
    const pending = [root];
    const { readdir } = await import("node:fs/promises");
    while (pending.length) {
      const current = pending.pop()!;
      for (const entry of await readdir(current, { withFileTypes: true })) {
        const target = path.join(current, entry.name);
        if (entry.isDirectory()) {
          if (!new Set(["dist", "node_modules"]).has(entry.name)) pending.push(target);
        } else if (/\.(ts|tsx)$/.test(entry.name)) {
          expect(await readFile(target, "utf8"), target).not.toContain(retiredField);
        }
      }
    }
  });
});
