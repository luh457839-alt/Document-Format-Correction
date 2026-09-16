import { describe, expect, it } from "vitest";
import { access, mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { createRealDocxFixture, REAL_DOCX_SAMPLES } from "./real-docx-fixtures.js";
import {
  findLibreOfficeExecutable,
  runLibreOfficeGate,
  type LibreOfficeCommandResult
} from "../release/libreoffice-gate.js";

async function exists(filePath: string): Promise<boolean> {
  try {
    await access(filePath);
    return true;
  } catch {
    return false;
  }
}

describe("LibreOffice release gate", () => {
  it("discovers soffice from PATH before standard Windows install locations", async () => {
    const result = await findLibreOfficeExecutable({
      platform: "win32",
      pathEnv: "C:\\Tools;C:\\Other",
      standardPaths: ["C:\\Program Files\\LibreOffice\\program\\soffice.exe"],
      fileExists: async (candidate) => candidate === "C:\\Other\\soffice.exe"
    });

    expect(result).toMatchObject({
      available: true,
      executablePath: "C:\\Other\\soffice.exe"
    });
    expect(result.searchedPaths.slice(0, 2)).toEqual([
      "C:\\Tools\\soffice.exe",
      "C:\\Tools\\soffice.com"
    ]);
  });

  it("converts every artifact, requires a non-empty PDF, and removes temp output", async () => {
    const commandOutputs: string[] = [];
    const command = async (_executable: string, args: string[]): Promise<LibreOfficeCommandResult> => {
      const outdir = args[args.indexOf("--outdir") + 1];
      const artifactPath = args[args.length - 1];
      const pdfPath = path.join(outdir, `${path.parse(artifactPath).name}.pdf`);
      commandOutputs.push(outdir);
      await mkdir(outdir, { recursive: true });
      await writeFile(pdfPath, Buffer.from("pdf"));
      return { exitCode: 0, stdout: "convert", stderr: "" };
    };

    const result = await runLibreOfficeGate(
      ["C:\\artifacts\\first.docx", "C:\\artifacts\\second.docx"],
      {
        executablePath: "C:\\Program Files\\LibreOffice\\program\\soffice.exe",
        runCommand: command,
        fileExists: async () => true
      }
    );

    expect(result.status).toBe("passed");
    expect(result.artifacts).toHaveLength(2);
    expect(result.artifacts.every((artifact) => artifact.status === "passed")).toBe(true);
    expect(commandOutputs).toHaveLength(2);
    for (const outputDir of commandOutputs) {
      expect(await exists(outputDir)).toBe(false);
    }
  });

  it("returns an explicit skipped result when LibreOffice is unavailable", async () => {
    const result = await runLibreOfficeGate(["output.docx"], {
      platform: "win32",
      pathEnv: "",
      standardPaths: ["C:\\Program Files\\LibreOffice\\program\\soffice.exe"],
      fileExists: async () => false
    });

    expect(result.status).toBe("skipped");
    expect(result.reason).toMatch(/LibreOffice|soffice|unavailable/i);
    expect(result.artifacts).toEqual([
      expect.objectContaining({
        artifactPath: "output.docx",
        status: "skipped",
        reason: expect.stringMatching(/LibreOffice|soffice|unavailable/i)
      })
    ]);
  });

  it("marks conversion timeouts as failed and still removes temp output", async () => {
    let outputDir = "";
    const command = async (_executable: string, args: string[]): Promise<LibreOfficeCommandResult> => {
      outputDir = args[args.indexOf("--outdir") + 1];
      await mkdir(outputDir, { recursive: true });
      return { exitCode: null, stdout: "", stderr: "hung", timedOut: true };
    };

    const result = await runLibreOfficeGate(["slow.docx"], {
      executablePath: "soffice",
      runCommand: command,
      fileExists: async () => true,
      timeoutMs: 10
    });

    expect(result.status).toBe("failed");
    expect(result.artifacts[0]).toMatchObject({
      status: "failed",
      errorCode: "LIBREOFFICE_CONVERSION_TIMEOUT"
    });
    expect(await exists(outputDir)).toBe(false);
  });

  it("enforces the timeout when a command runner never settles", async () => {
    const started = Date.now();
    const result = await runLibreOfficeGate(["never-returns.docx"], {
      executablePath: "soffice",
      runCommand: () => new Promise<LibreOfficeCommandResult>(() => undefined),
      fileExists: async () => true,
      timeoutMs: 10
    });

    expect(Date.now() - started).toBeLessThan(1000);
    expect(result).toMatchObject({
      status: "failed",
      artifacts: [{ status: "failed", errorCode: "LIBREOFFICE_CONVERSION_TIMEOUT" }]
    });
  });

  it("rejects a successful command when its PDF is missing or empty", async () => {
    const missing = await runLibreOfficeGate(["missing.docx"], {
      executablePath: "soffice",
      runCommand: async () => ({ exitCode: 0, stdout: "", stderr: "" }),
      fileExists: async () => true
    });
    expect(missing.artifacts[0]).toMatchObject({
      status: "failed",
      errorCode: "LIBREOFFICE_PDF_MISSING"
    });

    const empty = await runLibreOfficeGate(["empty.docx"], {
      executablePath: "soffice",
      runCommand: async (_executable, args) => {
        const outdir = args[args.indexOf("--outdir") + 1];
        const artifactPath = args[args.length - 1];
        await mkdir(outdir, { recursive: true });
        await writeFile(path.join(outdir, `${path.parse(artifactPath).name}.pdf`), Buffer.alloc(0));
        return { exitCode: 0, stdout: "", stderr: "" };
      },
      fileExists: async () => true
    });
    expect(empty.artifacts[0]).toMatchObject({
      status: "failed",
      errorCode: "LIBREOFFICE_PDF_EMPTY",
      pdfBytes: 0
    });
  });
});

const describeInstalledGate = process.env.DFC_RUN_LIBREOFFICE_TESTS === "1" ? describe : describe.skip;

describeInstalledGate("LibreOffice installed release artifacts", () => {
  it("converts each real DOCX fixture when explicitly enabled", async ({ skip }) => {
    const fixtures = [];
    try {
      for (const sample of REAL_DOCX_SAMPLES) {
        fixtures.push(await createRealDocxFixture(sample));
      }
      const result = await runLibreOfficeGate(fixtures.map((fixture) => fixture.docxPath));
      if (result.status === "skipped") {
        skip(result.reason ?? "LibreOffice is unavailable");
        return;
      }
      expect(result.status).toBe("passed");
      expect(result.artifacts).toHaveLength(REAL_DOCX_SAMPLES.length);
      expect(result.artifacts.every((artifact) => artifact.status === "passed")).toBe(true);
    } finally {
      await Promise.all(fixtures.map((fixture) => fixture.cleanup()));
    }
  }, 10 * 60 * 1000);
});
