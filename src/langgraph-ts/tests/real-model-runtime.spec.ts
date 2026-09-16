import { describe, expect, it } from "vitest";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { prepareRealModelFromEnv } from "./real-model-runtime.js";

async function createLocalConfig(): Promise<{ root: string; configPath: string }> {
  const root = await mkdtemp(path.join(os.tmpdir(), "dfc-real-model-runtime-test-"));
  const configPath = path.join(root, "config.json");
  await writeFile(
    configPath,
    JSON.stringify({
      chat: {
        base_url: "http://127.0.0.1:8080/v1",
        api_key: "test-secret-that-must-not-be-logged",
        model: "configured-model",
        temperature: 0
      },
      planner: {
        base_url: "http://127.0.0.1:8080/v1",
        api_key: "test-secret-that-must-not-be-logged",
        model: "configured-model",
        temperature: 0
      }
    }),
    "utf8"
  );
  return { root, configPath };
}

function response(body: string, status = 200): Response {
  return new Response(body, { status, headers: { "content-type": "application/json" } });
}

describe("real model local service lifecycle", () => {
  it("reuses a healthy loopback service and does not stop it", async () => {
    const { root, configPath } = await createLocalConfig();
    const requests: string[] = [];
    const powershellCalls: string[][] = [];
    try {
      const setup = await prepareRealModelFromEnv({
        configPath,
        fetchImpl: async (input) => {
          const url = String(input);
          requests.push(url);
          if (url.endsWith("/health")) return response("ok");
          return response(JSON.stringify({ data: [{ id: "local-model" }] }));
        },
        runPowerShell: async (args) => {
          powershellCalls.push(args);
          throw new Error("runPowerShell must not be called for a healthy service");
        }
      });

      expect(setup.model).toBeDefined();
      expect(setup.preflight?.model_id).toBe("local-model");
      expect(requests).toEqual(["http://127.0.0.1:8080/health", "http://127.0.0.1:8080/health", "http://127.0.0.1:8080/v1/models"]);
      await setup.cleanup();
      expect(powershellCalls).toHaveLength(0);
    } finally {
      await rm(root, { recursive: true, force: true });
    }
  });

  it("stops only a server started by this test run", async () => {
    const { root, configPath } = await createLocalConfig();
    const powershellCalls: string[][] = [];
    let healthCalls = 0;
    try {
      const setup = await prepareRealModelFromEnv({
        configPath,
        healthTimeoutMs: 1000,
        fetchImpl: async (input) => {
          const url = String(input);
          if (url.endsWith("/health")) {
            healthCalls += 1;
            if (healthCalls === 1) throw new Error("connection refused");
            return response("ok");
          }
          return response(JSON.stringify({ data: [{ id: "started-model" }] }));
        },
        runPowerShell: async (args) => {
          powershellCalls.push(args);
          return { stdout: args.includes("start") ? "STARTED PID=4321" : "", stderr: "" };
        }
      });

      expect(setup.model).toBeDefined();
      expect(healthCalls).toBe(3);
      await setup.cleanup();
      expect(powershellCalls).toEqual([
        ["-File", "D:\\llama.cpp\\start-llama-server.ps1", "start", "-HealthWaitSec", "5"],
        ["-Command", "Stop-Process -Id 4321 -Force -ErrorAction SilentlyContinue"]
      ]);
    } finally {
      await rm(root, { recursive: true, force: true });
    }
  });

  it("reports startup health failure and still cleans its own PID", async () => {
    const { root, configPath } = await createLocalConfig();
    const powershellCalls: string[][] = [];
    try {
      const setup = await prepareRealModelFromEnv({
        configPath,
        healthTimeoutMs: 20,
        fetchImpl: async (input) => {
          if (String(input).endsWith("/health")) throw new Error("connection refused");
          return response(JSON.stringify({ data: [] }));
        },
        runPowerShell: async (args) => {
          powershellCalls.push(args);
          return { stdout: "STARTED PID=9876", stderr: "" };
        }
      });

      expect(setup.model).toBeUndefined();
      expect(setup.reason).toMatch(/健康检查失败/);
      expect(powershellCalls).toEqual([
        ["-File", "D:\\llama.cpp\\start-llama-server.ps1", "start", "-HealthWaitSec", "5"],
        ["-Command", "Stop-Process -Id 9876 -Force -ErrorAction SilentlyContinue"]
      ]);
      await setup.cleanup();
    } finally {
      await rm(root, { recursive: true, force: true });
    }
  });
});
