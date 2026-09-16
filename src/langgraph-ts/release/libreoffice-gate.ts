import { access, mkdir, mkdtemp, rm, stat } from "node:fs/promises";
import { spawn } from "node:child_process";
import os from "node:os";
import path from "node:path";

export type LibreOfficeGateStatus = "passed" | "failed" | "skipped";

export interface LibreOfficePreflightResult {
  available: boolean;
  executablePath?: string;
  searchedPaths: string[];
  reason?: string;
}

export interface LibreOfficeCommandResult {
  exitCode: number | null;
  stdout: string;
  stderr: string;
  timedOut?: boolean;
}

export interface LibreOfficeArtifactResult {
  artifactPath: string;
  status: LibreOfficeGateStatus;
  pdfPath?: string;
  pdfBytes?: number;
  errorCode?:
    | "LIBREOFFICE_COMMAND_ERROR"
    | "LIBREOFFICE_CONVERSION_FAILED"
    | "LIBREOFFICE_CONVERSION_TIMEOUT"
    | "LIBREOFFICE_PDF_MISSING"
    | "LIBREOFFICE_PDF_EMPTY";
  reason?: string;
  stdout?: string;
  stderr?: string;
}

export interface LibreOfficeGateResult {
  status: LibreOfficeGateStatus;
  preflight: LibreOfficePreflightResult;
  executablePath?: string;
  reason?: string;
  artifacts: LibreOfficeArtifactResult[];
}

export interface LibreOfficeSearchOptions {
  platform?: NodeJS.Platform;
  env?: NodeJS.ProcessEnv;
  pathEnv?: string;
  standardPaths?: string[];
  fileExists?: (candidate: string) => Promise<boolean> | boolean;
}

export interface LibreOfficeGateOptions extends LibreOfficeSearchOptions {
  executablePath?: string;
  timeoutMs?: number;
  runCommand?: (
    executablePath: string,
    args: string[],
    timeoutMs: number
  ) => Promise<LibreOfficeCommandResult>;
  makeTempDirectory?: typeof mkdtemp;
  removeDirectory?: typeof rm;
  readStat?: typeof stat;
}

/** Locate soffice without invoking a shell or mutating PATH. */
export async function findLibreOfficeExecutable(
  options: LibreOfficeSearchOptions = {}
): Promise<LibreOfficePreflightResult> {
  const platform = options.platform ?? process.platform;
  const pathApi = platform === "win32" ? path.win32 : path.posix;
  const delimiter = platform === "win32" ? ";" : ":";
  const executableNames = platform === "win32"
    ? ["soffice.exe", "soffice.com", "soffice"]
    : ["soffice"];
  const pathEnv = options.pathEnv ?? options.env?.PATH ?? process.env.PATH ?? "";
  const searchedPaths: string[] = [];
  const fileExists = options.fileExists ?? defaultFileExists;

  for (const directory of pathEnv.split(delimiter).filter(Boolean)) {
    for (const executableName of executableNames) {
      const candidate = pathApi.join(directory, executableName);
      searchedPaths.push(candidate);
      if (await fileExists(candidate)) {
        return { available: true, executablePath: candidate, searchedPaths };
      }
    }
  }

  const standardPaths = options.standardPaths ?? (platform === "win32" ? defaultWindowsStandardPaths(options.env) : []);
  for (const candidate of standardPaths) {
    searchedPaths.push(candidate);
    if (await fileExists(candidate)) {
      return { available: true, executablePath: candidate, searchedPaths };
    }
  }

  return {
    available: false,
    searchedPaths,
    reason: `LibreOffice (soffice) is unavailable; searched ${searchedPaths.length} candidate path${searchedPaths.length === 1 ? "" : "s"}.`
  };
}

/** Convert generated DOCX artifacts to PDFs for an optional release gate. */
export async function runLibreOfficeGate(
  artifactPaths: string[],
  options: LibreOfficeGateOptions = {}
): Promise<LibreOfficeGateResult> {
  const preflight = options.executablePath
    ? {
        available: true,
        executablePath: options.executablePath,
        searchedPaths: []
      }
    : await findLibreOfficeExecutable(options);
  const executablePath = preflight.executablePath;

  if (artifactPaths.length === 0) {
    const reason = "No DOCX artifacts were supplied for LibreOffice conversion.";
    return {
      status: "skipped",
      preflight,
      executablePath,
      reason,
      artifacts: []
    };
  }

  if (!preflight.available || !executablePath) {
    const reason = preflight.reason ?? "LibreOffice (soffice) is unavailable.";
    return {
      status: "skipped",
      preflight,
      reason,
      artifacts: artifactPaths.map((artifactPath) => ({ artifactPath, status: "skipped", reason }))
    };
  }

  const makeTempDirectory = options.makeTempDirectory ?? mkdtemp;
  const removeDirectory = options.removeDirectory ?? rm;
  const readStat = options.readStat ?? stat;
  const runCommand = options.runCommand ?? runLibreOfficeCommand;
  const timeoutMs = options.timeoutMs ?? 120_000;
  const platform = options.platform ?? process.platform;
  let tempRoot: string;

  try {
    tempRoot = await makeTempDirectory(path.join(os.tmpdir(), "dfc-libreoffice-gate-"));
  } catch (error) {
    const reason = `Unable to create the LibreOffice temporary directory: ${error instanceof Error ? error.message : String(error)}`;
    return {
      status: "failed",
      preflight,
      executablePath,
      reason,
      artifacts: artifactPaths.map((artifactPath) => ({
        artifactPath,
        status: "failed",
        errorCode: "LIBREOFFICE_COMMAND_ERROR",
        reason
      }))
    };
  }

  const artifactResults: LibreOfficeArtifactResult[] = [];
  try {
    for (const [index, artifactPath] of artifactPaths.entries()) {
      artifactResults.push(
        await convertArtifact({
          artifactPath,
          executablePath,
          tempRoot,
          index,
          timeoutMs,
          platform,
          runCommand,
          readStat
        })
      );
    }
  } finally {
    await removeDirectory(tempRoot, { recursive: true, force: true });
  }

  const failed = artifactResults.some((result) => result.status === "failed");
  return {
    status: failed ? "failed" : "passed",
    preflight,
    executablePath,
    artifacts: artifactResults,
    ...(failed ? { reason: "One or more DOCX artifacts failed LibreOffice PDF conversion." } : {})
  };
}

interface ConvertArtifactOptions {
  artifactPath: string;
  executablePath: string;
  tempRoot: string;
  index: number;
  timeoutMs: number;
  platform: NodeJS.Platform;
  runCommand: NonNullable<LibreOfficeGateOptions["runCommand"]>;
  readStat: NonNullable<LibreOfficeGateOptions["readStat"]>;
}

async function convertArtifact(options: ConvertArtifactOptions): Promise<LibreOfficeArtifactResult> {
  const { artifactPath, executablePath, tempRoot, index, timeoutMs, platform, runCommand, readStat } = options;
  const outputDirectory = path.join(tempRoot, String(index));
  const pathApi = platform === "win32" ? path.win32 : path.posix;
  const pdfPath = path.join(outputDirectory, `${pathApi.parse(artifactPath).name}.pdf`);
  const args = ["--headless", "--convert-to", "pdf", "--outdir", outputDirectory, artifactPath];

  let commandResult: LibreOfficeCommandResult;
  try {
    await mkdir(outputDirectory, { recursive: true });
    commandResult = runCommand === runLibreOfficeCommand
      ? await runCommand(executablePath, args, timeoutMs)
      : await runCommandWithTimeout(runCommand, executablePath, args, timeoutMs);
  } catch (error) {
    return {
      artifactPath,
      status: "failed",
      errorCode: "LIBREOFFICE_COMMAND_ERROR",
      reason: error instanceof Error ? error.message : String(error)
    };
  }

  if (commandResult.timedOut) {
    return {
      artifactPath,
      status: "failed",
      errorCode: "LIBREOFFICE_CONVERSION_TIMEOUT",
      reason: `LibreOffice conversion timed out after ${timeoutMs} ms.`,
      stdout: commandResult.stdout,
      stderr: commandResult.stderr
    };
  }

  if (commandResult.exitCode !== 0) {
    return {
      artifactPath,
      status: "failed",
      errorCode: "LIBREOFFICE_CONVERSION_FAILED",
      reason: `LibreOffice exited with code ${String(commandResult.exitCode)}.`,
      stdout: commandResult.stdout,
      stderr: commandResult.stderr
    };
  }

  let pdfBytes: number;
  try {
    pdfBytes = (await readStat(pdfPath)).size;
  } catch {
    return {
      artifactPath,
      status: "failed",
      pdfPath,
      errorCode: "LIBREOFFICE_PDF_MISSING",
      reason: `LibreOffice did not produce the expected PDF: ${pdfPath}`,
      stdout: commandResult.stdout,
      stderr: commandResult.stderr
    };
  }

  if (pdfBytes <= 0) {
    return {
      artifactPath,
      status: "failed",
      pdfPath,
      pdfBytes,
      errorCode: "LIBREOFFICE_PDF_EMPTY",
      reason: `LibreOffice produced an empty PDF: ${pdfPath}`,
      stdout: commandResult.stdout,
      stderr: commandResult.stderr
    };
  }

  return {
    artifactPath,
    status: "passed",
    pdfPath,
    pdfBytes,
    stdout: commandResult.stdout,
    stderr: commandResult.stderr
  };
}

function runCommandWithTimeout(
  runCommand: NonNullable<LibreOfficeGateOptions["runCommand"]>,
  executablePath: string,
  args: string[],
  timeoutMs: number
): Promise<LibreOfficeCommandResult> {
  return new Promise((resolve, reject) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      resolve({ exitCode: null, stdout: "", stderr: "", timedOut: true });
    }, timeoutMs);

    void runCommand(executablePath, args, timeoutMs).then(
      (result) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        resolve(result);
      },
      (error: unknown) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        reject(error);
      }
    );
  });
}

async function defaultFileExists(candidate: string): Promise<boolean> {
  try {
    await access(candidate);
    return true;
  } catch {
    return false;
  }
}

function defaultWindowsStandardPaths(env: NodeJS.ProcessEnv = process.env): string[] {
  const programFiles = env.ProgramFiles ?? "C:\\Program Files";
  const programFilesX86 = env["ProgramFiles(x86)"] ?? "C:\\Program Files (x86)";
  return [
    path.win32.join(programFiles, "LibreOffice", "program", "soffice.exe"),
    path.win32.join(programFilesX86, "LibreOffice", "program", "soffice.exe"),
    path.win32.join(programFiles, "LibreOffice", "program", "soffice.com"),
    path.win32.join(programFilesX86, "LibreOffice", "program", "soffice.com")
  ];
}

function runLibreOfficeCommand(
  executablePath: string,
  args: string[],
  timeoutMs: number
): Promise<LibreOfficeCommandResult> {
  return new Promise((resolve) => {
    const child = spawn(executablePath, args, { windowsHide: true });
    let stdout = "";
    let stderr = "";
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      child.kill();
      resolve({ exitCode: null, stdout, stderr, timedOut: true });
    }, timeoutMs);

    child.stdout?.on("data", (chunk: Buffer | string) => { stdout += String(chunk); });
    child.stderr?.on("data", (chunk: Buffer | string) => { stderr += String(chunk); });
    child.once("error", (error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve({ exitCode: null, stdout, stderr: `${stderr}${error.message}` });
    });
    child.once("close", (exitCode) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve({ exitCode, stdout, stderr });
    });
  });
}
