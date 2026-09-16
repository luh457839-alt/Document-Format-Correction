import path from "node:path";

export function getRepoRoot(): string {
  return path.resolve(import.meta.dirname, "../../..");
}

export function getSessionsDir(): string {
  return path.join(getRepoRoot(), "sessions");
}

export function getOutputDir(): string {
  return path.join(getRepoRoot(), "output");
}

export function getAgentMediaDir(): string {
  return path.join(getRepoRoot(), ".tmp", "langgraph-ts-media");
}
