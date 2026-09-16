import { execFile as execFileCallback } from "node:child_process";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import {
  createRuntimeModelFromConfig,
  preflightRuntimeModelFromConfig,
  resolveModelConfigPath,
  type ModelEndpointPreflightResult
} from "../model/model-factory.js";
import type { RuntimeModelAdapter } from "../runtime/contracts.js";

const execFile = promisify(execFileCallback);
const LOCAL_LLAMA_SCRIPT = "D:\\llama.cpp\\start-llama-server.ps1";
const DEFAULT_HEALTH_TIMEOUT_MS = 180_000;
const DEFAULT_PREFLIGHT_TIMEOUT_MS = 20_000;

export interface RealModelSetup {
  model?: RuntimeModelAdapter;
  reason?: string;
  preflight?: ModelEndpointPreflightResult;
  cleanup: () => Promise<void>;
}

export interface RealModelSetupOptions {
  configPath?: string;
  preflightTimeoutMs?: number;
  healthTimeoutMs?: number;
  scriptPath?: string;
  runPowerShell?: (args: string[], timeoutMs: number) => Promise<{ stdout: string; stderr: string }>;
  fetchImpl?: typeof fetch;
}

/** Prepare a real-model test without leaking credentials or stopping external services. */
export async function prepareRealModelFromEnv(options: RealModelSetupOptions = {}): Promise<RealModelSetup> {
  const configPath = options.configPath ?? resolveModelConfigPath();
  const cleanupActions: Array<() => Promise<void>> = [];
  const cleanup = async (): Promise<void> => {
    for (const action of cleanupActions.splice(0).reverse()) {
      await action().catch(() => undefined);
    }
  };

  const localService = await ensureLocalLlamaServer(configPath, options);
  if (localService.cleanup) {
    cleanupActions.push(localService.cleanup);
  }
  if (localService.reason) {
    return { reason: localService.reason, cleanup };
  }

  const preflight = await preflightRuntimeModelFromConfig("chat", configPath, {
    timeoutMs: options.preflightTimeoutMs ?? DEFAULT_PREFLIGHT_TIMEOUT_MS,
    fetchImpl: options.fetchImpl
  });
  if (!preflight.ok) {
    return {
      reason: preflight.reason ?? "真实模型 provider preflight failed",
      preflight,
      cleanup
    };
  }

  let modelConfigPath = configPath;
  if (isLoopbackUrl(preflight.base_url) && preflight.model_id) {
    const tempDir = await mkdtemp(path.join(os.tmpdir(), "dfc-local-model-"));
    cleanupActions.push(() => rm(tempDir, { recursive: true, force: true }));
    modelConfigPath = path.join(tempDir, "dfc-local-model.json");
    const config = JSON.stringify(
      {
        chat: {
          base_url: preflight.base_url,
          api_key: "sk-local",
          model: preflight.model_id,
          temperature: 0
        },
        planner: {
          base_url: preflight.base_url,
          api_key: "sk-local",
          model: preflight.model_id,
          temperature: 0
        }
      },
      null,
      2
    );
    await writeFile(modelConfigPath, config, "utf8");
  }

  try {
    return {
      model: createRuntimeModelFromConfig("chat", modelConfigPath),
      preflight,
      cleanup
    };
  } catch (error) {
    await cleanup();
    return {
      reason: `无法创建真实模型：${error instanceof Error ? error.message : String(error)}`,
      preflight,
      cleanup: async () => undefined
    };
  }
}

interface LocalServiceResult {
  reason?: string;
  cleanup?: () => Promise<void>;
}

async function ensureLocalLlamaServer(configPath: string, options: RealModelSetupOptions): Promise<LocalServiceResult> {
  const configUrl = await readConfiguredBaseUrl(configPath);
  if (!configUrl || !isLoopbackUrl(configUrl)) {
    return {};
  }

  const healthUrl = `${new URL(configUrl).origin}/health`;
  const healthTimeoutMs = options.healthTimeoutMs ?? DEFAULT_HEALTH_TIMEOUT_MS;
  if (await probeHealth(healthUrl, Math.min(healthTimeoutMs, 2_000), options.fetchImpl)) {
    return {};
  }

  const scriptPath = options.scriptPath ?? LOCAL_LLAMA_SCRIPT;
  const runPowerShell = options.runPowerShell ?? defaultRunPowerShell;
  let output: { stdout: string; stderr: string };
  try {
    output = await runPowerShell(["-File", scriptPath, "start", "-HealthWaitSec", "5"], healthTimeoutMs + 30_000);
  } catch (error) {
    return {
      reason: `本地模型服务不可用，且无法启动 llama-server：${error instanceof Error ? error.message : String(error)}`
    };
  }

  const startedPid = parseStartedPid(`${output.stdout}\n${output.stderr}`);
  const healthReady = await waitForHealth(healthUrl, healthTimeoutMs, options.fetchImpl);
  if (!healthReady) {
    const cleanup = startedPid === undefined ? undefined : createProcessCleanup(startedPid, runPowerShell);
    await cleanup?.();
    return {
      reason: `本地模型服务健康检查失败：${healthUrl}`
    };
  }

  return {
    cleanup: startedPid === undefined ? undefined : createProcessCleanup(startedPid, runPowerShell)
  };
}

async function readConfiguredBaseUrl(configPath: string): Promise<string | undefined> {
  try {
    const { readFile } = await import("node:fs/promises");
    const rawText = await readFile(configPath, "utf8");
    const raw = JSON.parse(rawText.replace(/^\uFEFF/, "")) as { chat?: { base_url?: unknown } };
    return typeof raw.chat?.base_url === "string" && raw.chat.base_url.trim() ? raw.chat.base_url.trim() : undefined;
  } catch {
    return undefined;
  }
}

function parseStartedPid(output: string): number | undefined {
  const match = output.match(/STARTED\s+PID=(\d+)/i);
  return match ? Number(match[1]) : undefined;
}

function createProcessCleanup(
  pid: number,
  runPowerShell: NonNullable<RealModelSetupOptions["runPowerShell"]>
): () => Promise<void> {
  return async () => {
    await runPowerShell(["-Command", `Stop-Process -Id ${pid} -Force -ErrorAction SilentlyContinue`], 10_000);
  };
}

async function waitForHealth(url: string, timeoutMs: number, fetchImpl = fetch): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await probeHealth(url, Math.min(5_000, Math.max(100, deadline - Date.now())), fetchImpl)) {
      return true;
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  return false;
}

async function probeHealth(url: string, timeoutMs: number, fetchImpl = fetch): Promise<boolean> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetchImpl(url, { method: "GET", signal: controller.signal });
    return response.ok;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

async function defaultRunPowerShell(args: string[], timeoutMs: number): Promise<{ stdout: string; stderr: string }> {
  const command = process.platform === "win32" ? "powershell.exe" : "pwsh";
  const result = await execFile(command, ["-NoProfile", "-ExecutionPolicy", "Bypass", ...args], {
    timeout: timeoutMs,
    windowsHide: true,
    maxBuffer: 1024 * 1024
  });
  return { stdout: result.stdout, stderr: result.stderr };
}

function isLoopbackUrl(value: string): boolean {
  try {
    const hostname = new URL(value).hostname.toLowerCase();
    return hostname === "127.0.0.1" || hostname === "localhost" || hostname === "::1";
  } catch {
    return false;
  }
}
