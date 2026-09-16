import { afterEach, describe, expect, it } from "vitest";
import { createServer, type Server } from "node:http";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import {
  createRuntimeModelFromConfig,
  preflightRuntimeModelFromConfig,
  resolveModelConfigPath,
  resolveModelRequestTimeoutMs
} from "../model/model-factory.js";

const tempDirs: string[] = [];
const servers: Server[] = [];

afterEach(async () => {
  for (const server of servers.splice(0)) {
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
  await Promise.all(tempDirs.splice(0).map((dir) => rm(dir, { recursive: true, force: true })));
  delete process.env.DFC_MODEL_CONFIG_PATH;
  delete process.env.DFC_MODEL_REQUEST_TIMEOUT_MS;
});

describe("model factory configuration", () => {
  it("uses DFC_MODEL_CONFIG_PATH when no explicit config path is supplied", async () => {
    const dir = await mkdtemp(path.join(os.tmpdir(), "dfc-model-factory-"));
    tempDirs.push(dir);
    const configPath = path.join(dir, "model.json");
    await writeFile(
      configPath,
      JSON.stringify({
        chat: {
          base_url: "http://127.0.0.1:1/v1",
          api_key: "sk-test-only",
          model: "local-model"
        }
      }),
      "utf8"
    );
    process.env.DFC_MODEL_CONFIG_PATH = configPath;

    expect(resolveModelConfigPath()).toBe(configPath);
    expect(createRuntimeModelFromConfig()).toBeDefined();
  });

  it("uses the configured request timeout and defaults real acceptance to 120000ms", () => {
    expect(resolveModelRequestTimeoutMs()).toBe(120_000);
    process.env.DFC_MODEL_REQUEST_TIMEOUT_MS = "2345";
    expect(resolveModelRequestTimeoutMs()).toBe(2345);
    process.env.DFC_MODEL_REQUEST_TIMEOUT_MS = "not-a-number";
    expect(resolveModelRequestTimeoutMs()).toBe(120_000);
  });
});

describe("model endpoint preflight", () => {
  it("confirms a model id from /v1/models without exposing the API key", async () => {
    const server = createServer((request, response) => {
      if (request.url === "/health") {
        response.writeHead(200, { "content-type": "application/json" });
        response.end(JSON.stringify({ status: "ok" }));
        return;
      }
      if (request.url === "/v1/models") {
        response.writeHead(200, { "content-type": "application/json" });
        response.end(JSON.stringify({ data: [{ id: "local-model" }] }));
        return;
      }
      response.writeHead(404);
      response.end();
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
    servers.push(server);
    const address = server.address();
    if (!address || typeof address === "string") throw new Error("missing test server address");
    const baseUrl = `http://127.0.0.1:${address.port}/v1`;
    const dir = await mkdtemp(path.join(os.tmpdir(), "dfc-model-preflight-"));
    tempDirs.push(dir);
    const configPath = path.join(dir, "model.json");
    const secret = "sk-preflight-secret";
    await writeFile(configPath, JSON.stringify({ chat: { base_url: baseUrl, api_key: secret, model: "local-model" } }), "utf8");

    const result = await preflightRuntimeModelFromConfig("chat", configPath);

    expect(result.ok).toBe(true);
    expect(result.model_id).toBe("local-model");
    expect(result.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ provider_diagnostic_kind: "provider_preflight" })
      ])
    );
    expect(JSON.stringify(result)).not.toContain(secret);
  });

  it("classifies unreachable endpoints as provider_unavailable", async () => {
    const dir = await mkdtemp(path.join(os.tmpdir(), "dfc-model-preflight-"));
    tempDirs.push(dir);
    const configPath = path.join(dir, "model.json");
    await writeFile(
      configPath,
      JSON.stringify({ chat: { base_url: "http://127.0.0.1:1/v1", api_key: "sk-test-only", model: "local-model" } }),
      "utf8"
    );

    const result = await preflightRuntimeModelFromConfig("chat", configPath, { timeoutMs: 50 });

    expect(result.ok).toBe(false);
    expect(result.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ provider_diagnostic_kind: "provider_unavailable" })
      ])
    );
  });

  it("classifies malformed model responses as provider_protocol_error", async () => {
    const server = createServer((_request, response) => {
      response.writeHead(200, { "content-type": "application/json" });
      response.end(JSON.stringify({ unexpected: true }));
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
    servers.push(server);
    const address = server.address();
    if (!address || typeof address === "string") throw new Error("missing test server address");
    const dir = await mkdtemp(path.join(os.tmpdir(), "dfc-model-preflight-"));
    tempDirs.push(dir);
    const configPath = path.join(dir, "model.json");
    await writeFile(
      configPath,
      JSON.stringify({ chat: { base_url: `http://127.0.0.1:${address.port}/v1`, api_key: "sk-test-only", model: "local-model" } }),
      "utf8"
    );

    const result = await preflightRuntimeModelFromConfig("chat", configPath, { timeoutMs: 500 });

    expect(result.ok).toBe(false);
    expect(result.diagnostics).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ provider_diagnostic_kind: "provider_protocol_error" })
      ])
    );
  });
});
