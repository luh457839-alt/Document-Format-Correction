import { describe, expect, it } from "vitest";
import { scanActiveRuntimeReferences } from "../release/active-runtime-scan.js";
import path from "node:path";

const repositoryRoot = [process.cwd(), path.resolve(process.cwd(), ".."), path.resolve(process.cwd(), "..", "..")].find((candidate) => path.basename(candidate) === "Document Format Correction" || candidate.endsWith("Document Format Correction")) ?? path.resolve(process.cwd(), "..", "..");

describe("active runtime static guard", () => {
  it("reports no forbidden legacy writer or old CLI references in active source", async () => {
    const report = await scanActiveRuntimeReferences({ repositoryRoot });
    expect(report.scannedFiles.length).toBeGreaterThan(0);
    expect(report.violations).toEqual([]);
  });

  it("does not scan archive or test fixtures as active runtime", async () => {
    const report = await scanActiveRuntimeReferences({ repositoryRoot });
    expect(report.scannedFiles.some((file) => file.includes("archive\\legacy"))).toBe(false);
    expect(report.scannedFiles.some((file) => file.includes("tests\\"))).toBe(false);
  });
});
