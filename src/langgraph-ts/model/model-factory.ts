import { readFileSync } from "node:fs";
import path from "node:path";
import { ChatOpenAI } from "@langchain/openai";
import type { RuntimeDiagnostic, RuntimeModelAdapter } from "../runtime/contracts.js";
import { createChatOpenAITransport, createProviderModelAdapter, inferProviderName } from "./provider-adapter.js";

export type ModelConfigKey = "chat" | "planner";

export interface RawModelConfig {
  base_url?: string;
  api_key?: string;
  model?: string;
  temperature?: number;
  timeout_ms?: number;
}

interface RawConfigFile {
  chat?: RawModelConfig;
  planner?: RawModelConfig;
}

export interface ModelEndpointPreflightOptions {
  timeoutMs?: number;
  fetchImpl?: typeof fetch;
}

export interface ModelEndpointPreflightResult {
  ok: boolean;
  provider: string;
  base_url: string;
  model_configured?: string;
  model_id?: string;
  available_model_ids?: string[];
  diagnostics: RuntimeDiagnostic[];
  reason?: string;
}

const DEFAULT_MODEL_REQUEST_TIMEOUT_MS = 120_000;

export function createRuntimeModelFromConfig(
  key: ModelConfigKey = "chat",
  configPath = resolveModelConfigPath()
): RuntimeModelAdapter {
  const config = readModelConfig(configPath, key);
  const llm = new ChatOpenAI({
    apiKey: config.api_key,
    configuration: { baseURL: config.base_url },
    model: config.model,
    temperature: config.temperature ?? 0,
    timeout: resolveModelRequestTimeoutMs(config.timeout_ms)
  });

  return createProviderModelAdapter(
    {
      provider: inferProviderName(config.base_url, config.model),
      baseUrl: config.base_url,
      model: config.model,
      supportsReasoningContextReplay: /deepseek/i.test(`${config.base_url} ${config.model}`),
      maxInternalTurns: 3
    },
    createChatOpenAITransport(llm)
  );
}

export function tryCreateRuntimeModelFromConfig(
  key: ModelConfigKey = "chat",
  configPath = resolveModelConfigPath()
): { model: RuntimeModelAdapter } | { reason: string } {
  try {
    return { model: createRuntimeModelFromConfig(key, configPath) };
  } catch (error) {
    return {
      reason: `无法从配置加载真实模型，跳过真实模型冒烟：${error instanceof Error ? error.message : String(error)}`
    };
  }
}

export function resolveModelConfigPath(configPath?: string): string {
  return path.resolve(configPath ?? process.env.DFC_MODEL_CONFIG_PATH ?? resolveDefaultConfigPath());
}

export function resolveModelRequestTimeoutMs(configuredTimeoutMs?: number): number {
  const envValue = process.env.DFC_MODEL_REQUEST_TIMEOUT_MS;
  if (envValue !== undefined && /^\d+$/.test(envValue.trim())) {
    const parsed = Number(envValue);
    if (Number.isFinite(parsed) && parsed > 0) {
      return parsed;
    }
  }
  if (typeof configuredTimeoutMs === "number" && Number.isFinite(configuredTimeoutMs) && configuredTimeoutMs > 0) {
    return configuredTimeoutMs;
  }
  return DEFAULT_MODEL_REQUEST_TIMEOUT_MS;
}

export async function preflightRuntimeModelFromConfig(
  key: ModelConfigKey = "chat",
  configPath = resolveModelConfigPath(),
  options: ModelEndpointPreflightOptions = {}
): Promise<ModelEndpointPreflightResult> {
  let config: ReturnType<typeof readModelConfig>;
  try {
    config = readModelConfig(configPath, key);
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    return {
      ok: false,
      provider: "unknown",
      base_url: "",
      diagnostics: [
        {
          stage: "provider_preflight",
          provider_diagnostic_kind: "provider_protocol_error",
          error_code: "E_MODEL_CONFIG_INVALID",
          message
        }
      ],
      reason: `模型配置不可用：${message}`
    };
  }

  const provider = inferProviderName(config.base_url, config.model);
  const diagnostics: RuntimeDiagnostic[] = [];
  const timeoutMs = options.timeoutMs ?? resolveModelRequestTimeoutMs(config.timeout_ms);
  const fetchImpl = options.fetchImpl ?? fetch;
  const requestHeaders: Record<string, string> = { accept: "application/json" };
  if (config.api_key) {
    requestHeaders.authorization = `Bearer ${config.api_key}`;
  }

  if (isLoopbackEndpoint(config.base_url)) {
    const healthUrl = buildRootEndpoint(config.base_url, "health");
    const health = await fetchPreflightEndpoint(healthUrl, requestHeaders, timeoutMs, fetchImpl);
    if (!health.ok) {
      const diagnostic = buildPreflightDiagnostic(provider, config, health.kind, health.reason, {
        endpoint: "health",
        http_status: health.status
      });
      return {
        ok: false,
        provider,
        base_url: config.base_url,
        model_configured: config.model,
        diagnostics: [diagnostic],
        reason: health.reason
      };
    }
  }

  const modelsUrl = buildBaseEndpoint(config.base_url, "models");
  const models = await fetchPreflightEndpoint(modelsUrl, requestHeaders, timeoutMs, fetchImpl);
  if (!models.ok) {
    const diagnostic = buildPreflightDiagnostic(provider, config, models.kind, models.reason, {
      endpoint: "models",
      http_status: models.status
    });
    return {
      ok: false,
      provider,
      base_url: config.base_url,
      model_configured: config.model,
      diagnostics: [diagnostic],
      reason: models.reason
    };
  }

  let payload: unknown;
  try {
    payload = JSON.parse(models.body);
  } catch {
    const reason = "provider /models returned invalid JSON";
    const diagnostic = buildPreflightDiagnostic(provider, config, "provider_protocol_error", reason, {
      endpoint: "models"
    });
    return {
      ok: false,
      provider,
      base_url: config.base_url,
      model_configured: config.model,
      diagnostics: [diagnostic],
      reason
    };
  }

  const modelIds = extractModelIds(payload);
  if (modelIds.length === 0) {
    const reason = "provider /models response did not include any model id";
    const diagnostic = buildPreflightDiagnostic(provider, config, "provider_protocol_error", reason, {
      endpoint: "models"
    });
    return {
      ok: false,
      provider,
      base_url: config.base_url,
      model_configured: config.model,
      diagnostics: [diagnostic],
      reason
    };
  }

  const selectedModel = modelIds.includes(config.model) ? config.model : modelIds[0];
  diagnostics.push(
    buildPreflightDiagnostic(provider, config, "provider_preflight", "provider endpoint preflight succeeded", {
      endpoint: "models",
      model_id: selectedModel,
      available_model_ids: modelIds
    })
  );
  return {
    ok: true,
    provider,
    base_url: config.base_url,
    model_configured: config.model,
    model_id: selectedModel,
    available_model_ids: modelIds,
    diagnostics
  };
}

function readModelConfig(configPath: string, key: ModelConfigKey): Required<Pick<RawModelConfig, "base_url" | "api_key" | "model">> &
  Pick<RawModelConfig, "temperature" | "timeout_ms"> {
  const rawConfig = JSON.parse(readFileSync(configPath, "utf8").replace(/^\uFEFF/, "")) as RawConfigFile;
  const section = rawConfig[key];
  if (!section) {
    throw new Error(`配置文件缺少 '${key}' 段`);
  }
  const baseUrl = section.base_url?.trim();
  const apiKey = section.api_key?.trim();
  const model = section.model?.trim();
  if (!baseUrl || !apiKey || !model) {
    throw new Error(`配置文件 '${key}' 段缺少 base_url / api_key / model`);
  }
  return {
    base_url: baseUrl,
    api_key: apiKey,
    model,
    temperature: section.temperature,
    timeout_ms: section.timeout_ms
  };
}

function resolveDefaultConfigPath(): string {
  return path.resolve(process.cwd(), "..", "..", "config.json");
}

function isLoopbackEndpoint(baseUrl: string): boolean {
  try {
    const hostname = new URL(baseUrl).hostname.toLowerCase();
    return hostname === "127.0.0.1" || hostname === "localhost" || hostname === "::1";
  } catch {
    return false;
  }
}

function buildBaseEndpoint(baseUrl: string, endpoint: string): string {
  return `${baseUrl.replace(/\/+$/, "")}/${endpoint}`;
}

function buildRootEndpoint(baseUrl: string, endpoint: string): string {
  const parsed = new URL(baseUrl);
  return `${parsed.origin}/${endpoint}`;
}

async function fetchPreflightEndpoint(
  url: string,
  headers: Record<string, string>,
  timeoutMs: number,
  fetchImpl: typeof fetch
): Promise<
  | { ok: true; body: string; status: number }
  | { ok: false; kind: "provider_unavailable" | "provider_protocol_error"; reason: string; status?: number }
> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetchImpl(url, { method: "GET", headers, signal: controller.signal });
    const body = await response.text();
    if (!response.ok) {
      return {
        ok: false,
        kind: response.status === 408 || response.status === 429 || response.status >= 500 ? "provider_unavailable" : "provider_protocol_error",
        status: response.status,
        reason: `provider endpoint ${url} returned HTTP ${response.status}`
      };
    }
    return { ok: true, body, status: response.status };
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    return {
      ok: false,
      kind: "provider_unavailable",
      reason: `provider endpoint ${url} unavailable: ${message}`
    };
  } finally {
    clearTimeout(timer);
  }
}

function extractModelIds(payload: unknown): string[] {
  const data =
    typeof payload === "object" && payload !== null && Array.isArray((payload as { data?: unknown }).data)
      ? (payload as { data: unknown[] }).data
      : Array.isArray(payload)
        ? payload
        : [];
  return data
    .map((entry) => {
      if (typeof entry === "string") return entry.trim();
      if (typeof entry === "object" && entry !== null && typeof (entry as { id?: unknown }).id === "string") {
        return ((entry as { id: string }).id).trim();
      }
      return "";
    })
    .filter((id, index, ids): id is string => Boolean(id) && ids.indexOf(id) === index);
}

function buildPreflightDiagnostic(
  provider: string,
  config: ReturnType<typeof readModelConfig>,
  kind: NonNullable<RuntimeDiagnostic["provider_diagnostic_kind"]>,
  message: string,
  details: Record<string, unknown>
): RuntimeDiagnostic {
  return {
    stage: "provider_preflight",
    provider,
    provider_model: config.model,
    provider_base_url: config.base_url,
    provider_diagnostic_kind: kind,
    message,
    ...details
  };
}
