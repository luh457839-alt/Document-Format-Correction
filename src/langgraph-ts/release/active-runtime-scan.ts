import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

export interface ActiveRuntimeScanReport {
  scannedFiles: string[];
  violations: Array<{ file: string; pattern: string; line: number }>;
}

const TEXT_EXTENSIONS = new Set([".ts", ".tsx", ".js", ".jsx", ".py"]);
const FORBIDDEN_PATTERNS = [
  ["write", "_docx_from_ir"].join(""),
  ["Document", ".save("].join(""),
  ["UniversalDocxParser", ".save"].join(""),
  ["archive", "legacy"].join("/"),
  "archive" + String.fromCharCode(92) + "legacy",
  ["dist", "runtime", "cli.js"].join("/"),
  "dist" + String.fromCharCode(92) + "runtime" + String.fromCharCode(92) + "cli.js",
  ["dist", "templates", "template-cli.js"].join("/"),
  "dist" + String.fromCharCode(92) + "templates" + String.fromCharCode(92) + "template-cli.js"
] as const;

export async function scanActiveRuntimeReferences(input: { repositoryRoot: string }): Promise<ActiveRuntimeScanReport> {
  const repositoryRoot = path.resolve(input.repositoryRoot);
  const scannedFiles: string[] = [];
  const violations: ActiveRuntimeScanReport["violations"] = [];
  for (const root of ["src", "scripts"]) {
    await walk(path.join(repositoryRoot, root), async (filePath) => {
      if (!TEXT_EXTENSIONS.has(path.extname(filePath).toLowerCase())) return;
      const relative = path.relative(repositoryRoot, filePath);
      if (relative.endsWith(path.join("release", "active-runtime-scan.ts"))) return;
      if (relative.split(path.sep).some((part) => ["archive", "dist", "tests", "node_modules", "__pycache__"].includes(part))) return;
      scannedFiles.push(relative);
      const lines = (await readFile(filePath, "utf8")).split(/\r?\n/);
      lines.forEach((line, index) => {
        for (const pattern of FORBIDDEN_PATTERNS) {
          if (line.includes(pattern)) violations.push({ file: relative, pattern, line: index + 1 });
        }
      });
    });
  }
  return { scannedFiles: scannedFiles.sort(), violations };
}

async function walk(directory: string, visit: (filePath: string) => Promise<void>): Promise<void> {
  let entries;
  try { entries = await readdir(directory, { withFileTypes: true }); } catch { return; }
  for (const entry of entries) {
    const filePath = path.join(directory, entry.name);
    if (entry.isDirectory()) await walk(filePath, visit);
    else if (entry.isFile()) await visit(filePath);
  }
}
