import path from "node:path";
import { rm } from "node:fs/promises";
import {
  AIMessage,
  HumanMessage,
  SystemMessage,
  ToolMessage,
  mapChatMessagesToStoredMessages,
  mapStoredMessagesToChatMessages,
  type BaseMessage
} from "@langchain/core/messages";
import { Annotation, END, START, StateGraph, BaseCheckpointSaver } from "@langchain/langgraph";
import { randomUUID } from "node:crypto";
import { AgentError } from "../core/errors.js";
import { buildChatProjection } from "../projections/build-chat-projection.js";
import { buildTemplateProjection } from "../projections/build-template-projection.js";
import { parseDocumentBundle } from "../document-core/parse-document-bundle.js";
import type { OperationType } from "../core/types.js";
import { executeWriteTool } from "../tooling/write-tool.js";
import type { WriteTargetSpec } from "../tooling/contracts.js";
import { analyzeWriteTarget } from "../tooling/target-resolution.js";
import { compileWriteToolPatchSet } from "../tooling/patch-compilation.js";
import type { DocxPatchTarget } from "../document-core/docx-observation-schema.js";
import { DOCUMENT_AGENT_SYSTEM_PROMPT } from "../model/provider-adapter.js";
import type {
  AgentState,
  RuntimeCheckpointer,
  RuntimeMode,
  RunResult,
  RuntimeDeps,
  RuntimeInput,
  StoredAgentState
} from "./contracts.js";
import { applyDocxTransaction, inspectDocx } from "../document-kernel/index.js";
import { compileKernelTextPatchSet } from "./document-kernel-adapter.js";
import { appendRuntimeEventSoft, mapRuntimeEvent } from "./runtime-event-mapper.js";
import type { RuntimeEvent, RuntimeEventType } from "./contracts.js";

const CHECKPOINT_SCHEMA_VERSION = 3;

const DocumentAgentGraph = Annotation.Root({
  checkpoint_schema_version: Annotation<number>({ reducer: (_left, right) => right, default: () => CHECKPOINT_SCHEMA_VERSION }),
  messages: Annotation<BaseMessage[]>({
    reducer: (left, right) => left.concat(right),
    default: () => []
  }),
  mode: Annotation<RuntimeMode | undefined>({
    reducer: (_left, right) => right,
    default: () => undefined
  }),
  document_path: Annotation<string | undefined>({
    reducer: (_left, right) => right,
    default: () => undefined
  }),
  output_path: Annotation<string | undefined>({
    reducer: (_left, right) => right,
    default: () => undefined
  }),
  document_bundle: Annotation<AgentState["document_bundle"]>({ reducer: (_left, right) => right, default: () => undefined }),
  chat_projection: Annotation<AgentState["chat_projection"]>({
    reducer: (_left, right) => right,
    default: () => undefined
  }),
  template_projection: Annotation<AgentState["template_projection"]>({
    reducer: (_left, right) => right,
    default: () => undefined
  }),
  template_config: Annotation<AgentState["template_config"]>({
    reducer: (_left, right) => right,
    default: () => undefined
  }),
  semantic_tags: Annotation<string[]>({
    reducer: (_left, right) => right,
    default: () => []
  }),
  executed_patch_keys: Annotation<string[]>({
    reducer: (left, right) => left.concat(right),
    default: () => []
  }),
  diagnostics: Annotation<AgentState["diagnostics"]>({
    reducer: (left, right) => left.concat(right),
    default: () => []
  }),
  artifact_refs: Annotation<AgentState["artifact_refs"]>({
    reducer: (left, right) => left.concat(right),
    default: () => []
  }),
  projection_intent: Annotation<AgentState["projection_intent"]>({
    reducer: (_left, right) => right,
    default: () => undefined
  }),
  docx_source_handle: Annotation<AgentState["docx_source_handle"]>({ reducer: (_left, right) => right, default: () => undefined }),
  docx_patch_ledger: Annotation<AgentState["docx_patch_ledger"]>({ reducer: (_left, right) => right, default: () => [] }),
  pending_materialization: Annotation<boolean>({ reducer: (_left, right) => right, default: () => false }),
  mutation_revision: Annotation<number>({ reducer: (_left, right) => right, default: () => 0 }),
  last_materialized_revision: Annotation<number>({ reducer: (_left, right) => right, default: () => 0 }),
  docx_validation_report: Annotation<AgentState["docx_validation_report"]>({ reducer: (_left, right) => right, default: () => undefined }),
  docx_transaction_id: Annotation<AgentState["docx_transaction_id"]>({ reducer: (_left, right) => right, default: () => undefined })
});

class MinimalCheckpointSaver extends BaseCheckpointSaver {
  constructor(private readonly delegate: BaseCheckpointSaver) { super(delegate.serde); }
  getTuple(config: Parameters<BaseCheckpointSaver["getTuple"]>[0]): ReturnType<BaseCheckpointSaver["getTuple"]> { return this.delegate.getTuple(config); }
  list(config: any, options?: any): any { return this.delegate.list(config, options); }
  put(config: any, checkpoint: any, metadata: any, newVersions: any): any {
    const channel_values = { ...checkpoint.channel_values };
    delete channel_values.document_bundle;
    delete channel_values.docx_source_handle;
    delete channel_values.docx_transaction_id;
    return this.delegate.put(config, { ...checkpoint, channel_values }, metadata, newVersions);
  }
  putWrites(config: any, writes: any[], taskId: string): Promise<void> { return this.delegate.putWrites(config, writes, taskId); }
  deleteThread(threadId: string): Promise<void> { return this.delegate.deleteThread(threadId); }
}

export async function runDocumentAgentGraph(input: RuntimeInput, deps: RuntimeDeps): Promise<RunResult> {
  const runId = deps.run_id ?? randomUUID();
  const runtimeEvents: RuntimeEvent[] = [];
  const runtimeEventWarnings: string[] = [];
  let eventSeq = 0;
  const emitRuntimeEvent = (type: RuntimeEventType, payload: unknown): void => {
    const event = mapRuntimeEvent({ thread_id: input.thread_id, run_id: runId, seq: eventSeq++, type, source: "langgraph", payload });
    runtimeEvents.push(event);
    if (deps.event_persistence === "disabled" || !deps.event_log) return;
    const result = appendRuntimeEventSoft(deps.event_log, event);
    if (result.warning) runtimeEventWarnings.push(result.warning);
  };
  emitRuntimeEvent("run.started", { document_path: input.document_path });
  const checkpoint = deps.checkpoint;
  const nativeCheckpointer = deps.checkpointer;
  const nativeTuple = nativeCheckpointer ? await nativeCheckpointer.getTuple({ configurable: { thread_id: input.thread_id, checkpoint_ns: "" } }) : undefined;
  const nativeRestored = Boolean(nativeCheckpointer && nativeTuple);
  const restored = checkpoint
    ? restoreStoredState((await checkpoint.load(input.thread_id)) as StoredAgentState | undefined)
    : nativeTuple
      ? restoreNativeState(nativeTuple.checkpoint.channel_values)
      : undefined;
  const historicalDiagnostics = restored?.diagnostics ?? [];
  const sameDocument = restored?.document_path === input.document_path;
  const restoredArtifactCount = nativeRestored ? 0 : sameDocument ? restored?.artifact_refs.length ?? 0 : 0;
  const restoredMessages = restored?.messages ?? [];
  const initialMessages = nativeRestored
    ? [new HumanMessage(input.user_message)]
    : restoredMessages.length
    ? restoredMessages.concat([new HumanMessage(input.user_message)])
    : [new SystemMessage(DOCUMENT_AGENT_SYSTEM_PROMPT), new HumanMessage(input.user_message)];
  const initialMessageCount = nativeRestored ? restoredMessages.length + 1 : initialMessages.length;
  const initialState: typeof DocumentAgentGraph.State = {
    checkpoint_schema_version: CHECKPOINT_SCHEMA_VERSION,
    messages: initialMessages,
    mode: restored?.mode,
    document_path: input.document_path,
    output_path: input.output_path ?? (sameDocument ? restored?.output_path : undefined) ?? defaultOutputPath(input.document_path),
    document_bundle: sameDocument ? restored?.document_bundle : undefined,
    chat_projection: sameDocument ? restored?.chat_projection : undefined,
    template_projection: sameDocument ? restored?.template_projection : undefined,
    projection_intent: input.projection_intent ?? restored?.projection_intent,
    template_config: input.template_task ?? restored?.template_config,
    semantic_tags: restored?.semantic_tags ?? [],
    executed_patch_keys: sameDocument ? restored?.executed_patch_keys ?? [] : [],
    diagnostics: nativeRestored ? [] : restored?.diagnostics ?? [],
    artifact_refs: sameDocument ? restored?.artifact_refs ?? [] : [],
    docx_source_handle: sameDocument ? restored?.docx_source_handle : undefined,
    docx_patch_ledger: sameDocument ? restored?.docx_patch_ledger ?? [] : [],
    pending_materialization: sameDocument ? restored?.pending_materialization ?? false : false,
    mutation_revision: sameDocument ? restored?.mutation_revision ?? 0 : 0,
    last_materialized_revision: sameDocument ? restored?.last_materialized_revision ?? 0 : 0,
    docx_validation_report: sameDocument ? restored?.docx_validation_report : undefined,
    docx_transaction_id: randomUUID()
  };
  if (nativeRestored) {
    // Keep serializable ledger/revision/diagnostic state across native SQLite turns.
    delete (initialState as Record<string, unknown>).document_bundle;
    delete (initialState as Record<string, unknown>).docx_source_handle;
    delete (initialState as Record<string, unknown>).docx_transaction_id;
  }

  const graph = new StateGraph(DocumentAgentGraph)
    .addNode("intent_router", async (state) => routeIntent(state, input))
    .addNode("document_load_and_parse", async (state) => loadDocumentBundle(state, input))
    .addNode("projection_builder", async (state) => buildProjections(state))
    .addNode("reasoning", async (state) => reasoningNode(state, input, deps))
    .addNode("tools", async (state) => invokeWriteTools(state))
    .addNode("template_classifier", async (state) => classifyTemplate(state))
    .addNode("template_engine", async (state) => templateEngineNode(state))
    .addNode("direct_response", async (state) => directResponseNode(state, input, deps))
    .addNode("materialize_and_reconcile", async (state) => materializeNode(state))
    .addEdge(START, "intent_router")
    .addEdge("intent_router", "document_load_and_parse")
    .addEdge("document_load_and_parse", "projection_builder")
    .addConditionalEdges("projection_builder", (state) => routeByMode(state))
    .addConditionalEdges("reasoning", (state) => reactContinueOrFinish(state, initialMessageCount))
    .addEdge("template_classifier", "template_engine")
    .addConditionalEdges("template_engine", (state) => templateContinueOrFinish(state, initialMessageCount))
    .addConditionalEdges("tools", (state) => continueAfterTools(state, initialMessageCount))
    .addEdge("direct_response", END)
    .addEdge("materialize_and_reconcile", END)
    .compile(nativeCheckpointer ? { checkpointer: new MinimalCheckpointSaver(nativeCheckpointer) } : undefined);

  let state: typeof DocumentAgentGraph.State;
  try {
    const config = {
      recursionLimit: 40,
      ...(nativeCheckpointer ? { configurable: { thread_id: input.thread_id, checkpoint_ns: "" } } : {})
    };
    if (typeof (graph as unknown as { streamEvents?: unknown }).streamEvents === "function") {
      let stream: AsyncIterable<unknown> | undefined;
      let streamedState: typeof DocumentAgentGraph.State | undefined;
      try {
        stream = await (graph as unknown as { streamEvents: (value: unknown, options: unknown) => Promise<AsyncIterable<unknown>> }).streamEvents(initialState, { ...config, version: "v3" });
      } catch (error) {
        if (!isUnsupportedStreamEventsError(error)) throw error;
        state = await graph.invoke(initialState, config);
        emitRuntimeEvent("node.updated", { node: "invoke", fallback: "streamEvents" });
        streamedState = state;
      }
      if (stream) {
        for await (const rawEvent of stream) {
          emitStreamRuntimeEvents(rawEvent, emitRuntimeEvent);
          streamedState = extractStreamState(rawEvent) ?? streamedState;
        }
      }
      if (streamedState) {
        state = streamedState;
      } else {
        const output = stream && (stream as AsyncIterable<unknown> & { output?: Promise<typeof DocumentAgentGraph.State> }).output;
        if (!output) throw new Error("E_RUNTIME_STREAM_OUTPUT_MISSING");
        state = await output;
      }
    } else {
      state = await graph.invoke(initialState, config);
    }
    emitRuntimeEvent("run.completed", { reply: extractReply((state as AgentState).messages) });
  } catch (error) {
    if (isGraphRecursionLimitError(error)) {
      const failedState = {
        ...(initialState as AgentState),
        messages: initialMessages.concat([
          new AIMessage("runtime_graph_recursion_limit: model did not reach a stop condition before the graph recursion limit.")
        ]),
        diagnostics: (initialState.diagnostics ?? []).concat([
          {
            stage: "runtime_graph",
            error_code: "E_GRAPH_RECURSION_LIMIT",
            message: error instanceof Error ? error.message : String(error)
          }
        ])
      } satisfies AgentState;
      if (checkpoint) {
        await checkpoint.save(input.thread_id, storeState(failedState));
      }
      return {
        state: failedState,
        reply: extractReply(failedState.messages),
        turnDiagnostics: diagnosticsSince(failedState.diagnostics, historicalDiagnostics),
        artifacts: {}, run_id: runId, runtime_events: runtimeEvents, runtime_event_warnings: runtimeEventWarnings
      };
    }
    emitRuntimeEvent("run.failed", { error: error instanceof Error ? error.message : String(error) });
    throw error;
  }
  const reply = extractReply((state as AgentState).messages);
  (state as AgentState).artifact_refs = uniqueArtifactRefs((state as AgentState).artifact_refs);
  const outputDocx = (state as AgentState).artifact_refs.slice(restoredArtifactCount).find((artifact) => artifact.kind === "docx")?.path;
  if (checkpoint) {
    try {
      await checkpoint.save(input.thread_id, storeState(state as AgentState));
    } catch (error) {
      if (outputDocx) await rm(outputDocx, { force: true }).catch(() => undefined);
      throw error;
    }
  }
  return {
    state: state as AgentState,
    reply,
    turnDiagnostics: diagnosticsSince((state as AgentState).diagnostics, historicalDiagnostics),
    artifacts: {
      ...(outputDocx ? { output_docx_path: outputDocx } : {})
    }, run_id: runId, runtime_events: runtimeEvents, runtime_event_warnings: runtimeEventWarnings
  };
}

function isUnsupportedStreamEventsError(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return /streamEvents|stream events|version.?v3|not implemented|unsupported/i.test(message);
}

function emitStreamRuntimeEvents(rawEvent: unknown, emit: (type: RuntimeEventType, payload: unknown) => void): void {
  if (!rawEvent || typeof rawEvent !== "object") return;
  const event = rawEvent as Record<string, unknown>;
  const method = typeof event.method === "string" ? event.method : "";
  const params = event.params && typeof event.params === "object" ? event.params as Record<string, unknown> : {};
  const node = typeof params.node === "string" ? params.node : Array.isArray(params.namespace) ? params.namespace.at(-1) : undefined;
  const data = params.data;
  if (method === "tools") {
    const toolEvent = data && typeof data === "object" ? data as Record<string, unknown> : {};
    const type = toolEvent.event === "tool-error" ? "tool.failed" : toolEvent.event === "tool-started" ? "tool.started" : "tool.completed";
    emit(type, { node, ...toolEvent });
  } else if (method === "updates" || method === "lifecycle") {
    emit("node.updated", { node, data });
  } else if (method === "values" && data && typeof data === "object") {
    const values = data as Record<string, unknown>;
    const artifacts = values.artifact_refs;
    if (Array.isArray(artifacts)) {
      for (const artifact of artifacts) emit("artifact.created", { node, artifact });
    }
  }
}

function extractStreamState(rawEvent: unknown): typeof DocumentAgentGraph.State | undefined {
  if (!rawEvent || typeof rawEvent !== "object") return undefined;
  const event = rawEvent as Record<string, unknown>;
  if (event.method !== "values" || !event.params || typeof event.params !== "object") return undefined;
  const data = (event.params as Record<string, unknown>).data;
  return data && typeof data === "object" && !Array.isArray(data) ? data as typeof DocumentAgentGraph.State : undefined;
}

function routeIntent(state: typeof DocumentAgentGraph.State, input: RuntimeInput): Partial<typeof DocumentAgentGraph.State> {
  if (input.template_task) {
    return {
      mode: "template",
      template_config: input.template_task,
      projection_intent: input.projection_intent ?? state.projection_intent
    };
  }
  const latestUserMessage = input.user_message;
  if (/(解释|说明|不要修改|clarify)/i.test(latestUserMessage)) {
    return { mode: "clarify", projection_intent: input.projection_intent ?? state.projection_intent };
  }
  return { mode: "chat", projection_intent: input.projection_intent ?? state.projection_intent };
}

async function loadDocumentBundle(
  state: typeof DocumentAgentGraph.State,
  input: RuntimeInput
): Promise<Partial<typeof DocumentAgentGraph.State>> {
  if (state.document_bundle && state.document_path === input.document_path) {
    if (state.docx_source_handle) return {};
    const inspection = await inspectDocx({ sourcePath: input.document_path });
    return { docx_source_handle: inspection.handle };
  }
  const bundle = await parseDocumentBundle({
    docxPath: input.document_path,
    mediaDir: path.join(path.dirname(input.document_path), ".runtime-media")
  });
  const inspection = await inspectDocx({ sourcePath: input.document_path });
  return {
    document_path: input.document_path,
    output_path: state.output_path ?? defaultOutputPath(input.document_path),
    document_bundle: bundle,
    docx_source_handle: inspection.handle,
    docx_patch_ledger: state.docx_patch_ledger
  };
}

function buildProjections(state: typeof DocumentAgentGraph.State): Partial<typeof DocumentAgentGraph.State> {
  if (!state.document_bundle) {
    return {};
  }
  const diagnostics: AgentState["diagnostics"] = [];
  const update: Partial<typeof DocumentAgentGraph.State> = {};

  try {
    update.chat_projection = buildChatProjection(state.document_bundle, {
      focusRegexProbe: state.projection_intent?.focus_regex_probe,
      textBudget: state.projection_intent?.chat_text_budget,
      neighborWindow: state.projection_intent?.chat_neighbor_window
    });
  } catch (error) {
    diagnostics.push(toProjectionDiagnostic("chat_projection", error));
  }

  try {
    update.template_projection = buildTemplateProjection(state.document_bundle, {
      localContextWindow: state.projection_intent?.template_local_context_window,
      textBudget: state.projection_intent?.template_text_budget,
      maxBatchBudget: state.projection_intent?.template_batch_budget,
      includeSemanticFeatures: true
    });
  } catch (error) {
    diagnostics.push(toProjectionDiagnostic("template_projection", error));
  }

  return {
    ...update,
    ...(diagnostics.length > 0 ? { diagnostics } : {})
  };
}

async function reasoningNode(
  state: typeof DocumentAgentGraph.State,
  input: RuntimeInput,
  deps: RuntimeDeps
): Promise<Partial<typeof DocumentAgentGraph.State>> {
  if (!state.chat_projection) {
    return {
      messages: [new AIMessage("聊天投影构建失败，无法继续推理。")]
    };
  }
  const message = await deps.model.invoke(buildReasoningMessages(state), input);
  const diagnostics = extractModelDiagnostics(message);
  return {
    messages: [message],
    ...(diagnostics.length > 0 ? { diagnostics } : {})
  };
}

function classifyTemplate(state: typeof DocumentAgentGraph.State): Partial<typeof DocumentAgentGraph.State> {
  if (!state.template_projection) {
    return {
      messages: [new AIMessage("模板投影构建失败，无法执行模板分类。")],
      diagnostics: [
        {
          stage: "template_classifier",
          error_code: "E_TEMPLATE_CLASSIFICATION_ABORTED",
          message: "template projection is missing"
        }
      ]
    };
  }
  const paragraphs = state.template_projection.batches.flatMap((batch) => batch.paragraphs);
  if (paragraphs.some((paragraph) => !hasRequiredTemplateFields(paragraph))) {
    return {
      messages: [new AIMessage("模板分类输入字段不完整，已阻断模板执行。")],
      diagnostics: [
        {
          stage: "template_classifier",
          error_code: "E_TEMPLATE_CLASSIFICATION_REQUIRED_FIELDS_MISSING",
          message: "template projection paragraphs are missing classifier-required fields"
        }
      ]
    };
  }
  const semanticTags = classifyTemplateProjection(state.template_projection);
  return {
    semantic_tags: semanticTags,
    diagnostics: [
      {
        stage: "template_classifier",
        semantic_tags: semanticTags,
        batch_count: state.template_projection.batches.length
      }
    ]
  };
}

function templateEngineNode(state: typeof DocumentAgentGraph.State): Partial<typeof DocumentAgentGraph.State> {
  const config = state.template_config;
  if (!config) {
    return {
      messages: [new AIMessage("模板配置缺失，无法执行。")]
    };
  }
  if (!state.semantic_tags.length) {
    return {
      messages: [new AIMessage("模板分类失败，未生成写入动作。")]
    };
  }
  return {
    messages: [
      new AIMessage({
        content: `模板 ${config.template_id} 已基于分类标签生成写入动作。`,
        tool_calls: [
          {
            id: `template-tool-${config.tool_input.request_id}`,
            name: "write_document",
            args: config.tool_input
          }
        ]
      })
    ]
  };
}

async function directResponseNode(
  state: typeof DocumentAgentGraph.State,
  input: RuntimeInput,
  deps: RuntimeDeps
): Promise<Partial<typeof DocumentAgentGraph.State>> {
  const message = await deps.model.invoke(state.messages, input);
  const diagnostics = extractModelDiagnostics(message);
  return {
    messages: [message],
    ...(diagnostics.length > 0 ? { diagnostics } : {})
  };
}

async function materializeNode(state: typeof DocumentAgentGraph.State): Promise<Partial<typeof DocumentAgentGraph.State>> {
  const outputPath = state.output_path;
  if (!outputPath || !state.document_bundle) {
    return { pending_materialization: true };
  }
  const handle = state.docx_source_handle;
  if (!handle || state.docx_patch_ledger.length === 0) return {
    pending_materialization: true,
    diagnostics: [{ stage: "materialize", error_code: "E_DOCX_PATCH_LEDGER_EMPTY", message: `No kernel patch ledger is available (handle=${Boolean(handle)}, ledger=${state.docx_patch_ledger.length}).` }]
  };
  const artifactDir = path.join(path.dirname(outputPath), ".dfc-artifacts");
  const parsed = path.parse(outputPath);
  const artifactPath = path.join(artifactDir, `${parsed.name}.${state.docx_transaction_id ?? randomUUID()}${parsed.ext || ".docx"}`);
  const materialized = await applyDocxTransaction({ sourcePath: handle.sourcePath, sourceSha256: handle.sourceSha256, outputPath: artifactPath, patchSets: state.docx_patch_ledger });
  if (!materialized.ok) return {
    pending_materialization: true,
    diagnostics: [{ stage: "materialize", error_code: materialized.error.code, message: materialized.error.message, validation: materialized.validation }]
  };
  let reparsed: AgentState["document_bundle"];
  try {
    reparsed = await parseDocumentBundle({ docxPath: materialized.outputPath, mediaDir: path.join(artifactDir, ".runtime-media") });
  } catch (error) {
    await rm(materialized.outputPath, { force: true }).catch(() => undefined);
    return {
      pending_materialization: true,
      diagnostics: [{ stage: "materialize", error_code: "E_DOCX_AUTHORITATIVE_REPARSE_FAILED", message: error instanceof Error ? error.message : String(error) }]
    };
  }
  return {
    document_bundle: reparsed,
    pending_materialization: false,
    last_materialized_revision: state.mutation_revision,
    docx_validation_report: materialized.validation,
    artifact_refs: [{ kind: "docx", path: materialized.outputPath }],
    diagnostics: [{ stage: "materialize", output_path: materialized.outputPath, changed_part_paths: materialized.changedPartPaths, source_sha256: handle.sourceSha256, output_sha256: materialized.outputSha256, validation: materialized.validation }]
  };
}

function routeByMode(state: typeof DocumentAgentGraph.State): string {
  if (state.mode === "template") {
    return "template_classifier";
  }
  if (state.mode === "clarify") {
    return "direct_response";
  }
  return "reasoning";
}

function reactContinueOrFinish(state: typeof DocumentAgentGraph.State, initialMessageCount: number): string {
  const last = state.messages.at(-1);
  if (last instanceof AIMessage && Array.isArray(last.tool_calls) && last.tool_calls.length > 0) {
    return "tools";
  }
  if (shouldMaterialize(state, initialMessageCount)) {
    return "materialize_and_reconcile";
  }
  return END;
}

function templateContinueOrFinish(state: typeof DocumentAgentGraph.State, initialMessageCount: number): string {
  const last = state.messages.at(-1);
  if (last instanceof AIMessage && Array.isArray(last.tool_calls) && last.tool_calls.length > 0) {
    return "tools";
  }
  return shouldMaterialize(state, initialMessageCount) ? "materialize_and_reconcile" : END;
}

async function invokeWriteTools(state: typeof DocumentAgentGraph.State): Promise<Partial<typeof DocumentAgentGraph.State>> {
  const last = state.messages.at(-1);
  if (!(last instanceof AIMessage) || !Array.isArray(last.tool_calls) || last.tool_calls.length === 0) {
    return {};
  }

  const toolMessages: ToolMessage[] = [];
  let workingBundle = state.document_bundle;
  const newExecutedPatchKeys: string[] = [];
  const newKernelPatchSets: AgentState["docx_patch_ledger"] = [];

  for (const toolCall of last.tool_calls) {
    if (toolCall.name !== "write_document") {
      toolMessages.push(
        new ToolMessage({
          content: `Unsupported tool '${toolCall.name}'.`,
          tool_call_id: toolCall.id ?? "unsupported_tool",
          status: "error",
          artifact: {
            state_update: {
              diagnostics: [
                {
                  stage: "write_tool",
                  error_code: "E_UNSUPPORTED_TOOL_NAME",
                  message: `Unsupported tool '${toolCall.name}'.`
                }
              ]
            }
          }
        })
      );
      continue;
    }

    const toolMessage = await executeWriteDocumentCall(
      workingBundle,
      state.document_path ?? "",
      state.executed_patch_keys.concat(newExecutedPatchKeys),
      state.docx_patch_ledger.concat(newKernelPatchSets),
      toolCall.args as WriteDocumentToolInput,
      toolCall.id ?? "write_document"
    );
    toolMessages.push(toolMessage);

    const stateUpdate = toolMessage.artifact?.state_update as Partial<typeof DocumentAgentGraph.State> | undefined;
    if (stateUpdate?.document_bundle) {
      workingBundle = stateUpdate.document_bundle;
    }
    if (stateUpdate?.executed_patch_keys) {
      newExecutedPatchKeys.push(...stateUpdate.executed_patch_keys);
    }
    if (stateUpdate?.docx_patch_ledger) {
      newKernelPatchSets.push(...stateUpdate.docx_patch_ledger);
    }
  }

  return mergeToolArtifacts(state, toolMessages);
}

type WriteDocumentToolInput = {
  request_id: string;
  operation: OperationType;
  target: WriteTargetSpec;
  payload: Record<string, unknown>;
  idempotency_key?: string;
};

async function executeWriteDocumentCall(
  bundle: AgentState["document_bundle"],
  sourcePath: string,
  executedPatchKeys: string[],
  priorPatchSets: AgentState["docx_patch_ledger"],
  rawInput: WriteDocumentToolInput,
  toolCallId: string
): Promise<ToolMessage> {
  if (!bundle) {
    return new ToolMessage({
      content: "Document bundle is not loaded.",
      tool_call_id: toolCallId,
      status: "error",
      artifact: {
        state_update: {
          diagnostics: [
            {
              stage: "write_tool",
              error_code: "E_DOCUMENT_BUNDLE_MISSING",
              message: "Document bundle is not loaded."
            }
          ]
        }
      }
    });
  }

  const execution = executeWriteTool(bundle, rawInput, {
    executed_patch_keys: executedPatchKeys
  });
  if (!execution.ok) {
    return new ToolMessage({
      content: JSON.stringify(execution),
      tool_call_id: toolCallId,
      status: "error",
      artifact: {
        state_update: {
          diagnostics: [
            {
              ...execution,
              stage: "write_tool",
              validation_stage: execution.stage,
              request_id: rawInput.request_id
            }
          ]
        }
      }
    });
  }

  const analysis = analyzeWriteTarget(bundle, rawInput.target, rawInput.payload);
  try {
    const compilation = compileWriteToolPatchSet(bundle, rawInput, analysis);
    const targetMap = new Map(
      ((bundle.document_ast.patchTargets as DocxPatchTarget[]) ?? []).map((target) => [target.id, target] as const)
    );
    const patchTargets = compilation.patchSet.targets?.map((target) => targetMap.get(target.id) ?? target) ?? [];
    const kernelPatchSet = await compileKernelTextPatchSet({
      sourcePath,
      priorPatchSets,
      targets: patchTargets,
      operations: compilation.patchSet.operations
    });
    const mutation = {
      changed: execution.executed && (kernelPatchSet.operations?.length ?? 0) > 0,
      changed_part_paths: execution.executed ? compilation.partPaths : []
    };
    const patchOperationCount = compilation.patchSet.operations.length;
    const changedPartPaths = mutation.changed_part_paths;
    const noEffectDiagnostic =
      execution.executed && !mutation.changed
        ? {
            error_code: "E_PATCH_NO_EFFECT",
            message: "Patch operations executed but produced no XML changes."
          }
        : {};
    return new ToolMessage({
      content: execution.executed && !mutation.changed ? "Patch operations executed but produced no XML changes." : execution.summary,
      tool_call_id: toolCallId,
      status: "success",
      artifact: {
        state_update: {
          ...(execution.idempotency_key && execution.executed ? { executed_patch_keys: [execution.idempotency_key] } : {}),
          ...(execution.executed && mutation.changed ? { docx_patch_ledger: [kernelPatchSet] } : {}),
          diagnostics: [
            {
              stage: "write_tool",
              request_id: rawInput.request_id,
              executed: execution.executed,
              skip_reason: execution.skip_reason,
              idempotency_key: execution.idempotency_key,
              target_count: execution.target_count,
              patch_operation_count: patchOperationCount,
              mutation_changed: mutation.changed,
              changed_part_paths: changedPartPaths,
              kernel_ready: true,
              ...noEffectDiagnostic
            },
            ...(execution.diagnostics ?? []).map((entry) => ({
              ...entry,
              stage: "write_tool",
              diagnostic_kind: "write_tool_detail"
            }))
          ]
        }
      }
    });
  } catch (error) {
    return new ToolMessage({
      content: error instanceof Error ? error.message : String(error),
      tool_call_id: toolCallId,
      status: "error",
      artifact: {
        state_update: {
          diagnostics: [
            {
              stage: "write_tool",
              request_id: rawInput.request_id,
              executed: false,
              error_code: error instanceof AgentError ? error.code : "E_WRITE_TOOL_FAILED",
              message: error instanceof Error ? error.message : String(error)
            }
          ]
        }
      }
    });
  }
}

function mergeToolArtifacts(
  state: typeof DocumentAgentGraph.State,
  toolMessages: ToolMessage[]
): Partial<typeof DocumentAgentGraph.State> {
  const update: Partial<typeof DocumentAgentGraph.State> = {
    messages: toolMessages
  };
  for (const message of toolMessages) {
    const stateUpdate = message.artifact?.state_update as Partial<typeof DocumentAgentGraph.State> | undefined;
    if (!stateUpdate) {
      continue;
    }
    if (stateUpdate.document_bundle) {
      update.document_bundle = stateUpdate.document_bundle;
    }
    if (stateUpdate.executed_patch_keys) {
      update.executed_patch_keys = stateUpdate.executed_patch_keys;
    }
    if (stateUpdate.docx_patch_ledger) {
      update.docx_patch_ledger = (update.docx_patch_ledger ?? state.docx_patch_ledger).concat(stateUpdate.docx_patch_ledger);
    }
    if (stateUpdate.diagnostics) {
      update.diagnostics = (update.diagnostics ?? []).concat(stateUpdate.diagnostics);
    }
  }
  const appendedPatchCount = update.docx_patch_ledger?.length ?? 0;
  if (appendedPatchCount > 0) {
    update.pending_materialization = true;
    update.mutation_revision = state.mutation_revision + appendedPatchCount;
  }
  return update;
}

function continueAfterTools(state: typeof DocumentAgentGraph.State, initialMessageCount: number): string {
  if (state.mode === "template") {
    return shouldMaterialize(state, initialMessageCount) ? "materialize_and_reconcile" : END;
  }
  return "reasoning";
}

function shouldMaterialize(state: typeof DocumentAgentGraph.State, initialMessageCount: number): boolean {
  const hasCurrentToolError = state.messages
    .slice(initialMessageCount)
    .some((message) => message instanceof ToolMessage && message.status === "error");
  return (
    state.pending_materialization &&
    state.mutation_revision > state.last_materialized_revision &&
    state.docx_patch_ledger.length > 0 &&
    !hasCurrentToolError
  );
}

function buildReasoningMessages(state: typeof DocumentAgentGraph.State): BaseMessage[] {
  if (!state.chat_projection) {
    return state.messages;
  }
  const projectionSummary = {
    kind: state.chat_projection.kind,
    diagnostics: state.chat_projection.diagnostics,
    focusParagraphs: state.chat_projection.paragraphs
      .filter((paragraph) => paragraph.focusPriority === "regex_hit" || paragraph.focusPriority === "regex_neighbor")
      .map((paragraph) => ({
        paragraphId: paragraph.paragraphId,
        focusPriority: paragraph.focusPriority,
        text: paragraph.text
      })),
    emphasisRuns: state.chat_projection.emphasisRuns.slice(0, 6)
  };
  return state.messages.concat([new HumanMessage(`projection_context=${JSON.stringify(projectionSummary, null, 2)}`)]);
}

function toProjectionDiagnostic(projectionKind: string, error: unknown): AgentState["diagnostics"][number] {
  if (error instanceof AgentError) {
    return {
      stage: "projection_builder",
      projection_kind: projectionKind,
      error_code: error.code,
      message: error.message
    };
  }
  return {
    stage: "projection_builder",
    projection_kind: projectionKind,
    error_code: "E_PROJECTION_BUILD_FAILED",
    message: error instanceof Error ? error.message : String(error)
  };
}

function toMaterializeDiagnostic(stage: "reconcile" | "materialize", error: unknown): AgentState["diagnostics"][number] {
  if (error instanceof AgentError) {
    return {
      stage,
      error_code: error.code,
      message: error.message
    };
  }
  return {
    stage,
    error_code: stage === "reconcile" ? "E_RECONCILE_FAILED" : "E_MATERIALIZE_FAILED",
    message: error instanceof Error ? error.message : String(error)
  };
}

function hasRequiredTemplateFields(paragraph: NonNullable<AgentState["template_projection"]>["paragraphs"][number]): boolean {
  return (
    typeof paragraph.paragraphId === "string" &&
    typeof paragraph.text === "string" &&
    typeof paragraph.bucketType === "string" &&
    typeof paragraph.paragraphIndex === "number" &&
    typeof paragraph.isImageDominant === "boolean" &&
    Boolean(paragraph.localContext) &&
    Array.isArray(paragraph.localContext.before) &&
    Array.isArray(paragraph.localContext.after)
  );
}

function classifyTemplateProjection(projection: NonNullable<AgentState["template_projection"]>): string[] {
  const tags = new Set<string>();
  const paragraphs = projection.batches.flatMap((batch) => batch.paragraphs);
  if (paragraphs.some((paragraph) => paragraph.bucketType === "heading" || paragraph.headingLevel !== undefined)) {
    tags.add("structured_headings");
  }
  if (paragraphs.some((paragraph) => Boolean(paragraph.numberingPattern))) {
    tags.add("numbered_sections");
  }
  if (paragraphs.some((paragraph) => paragraph.isImageDominant)) {
    tags.add("image_dominant_blocks");
  }
  if (paragraphs.some((paragraph) => paragraph.bucketType === "table_text")) {
    tags.add("table_mixed_content");
  }
  if (paragraphs.some((paragraph) => paragraph.bucketType === "body" && paragraph.localContext.after.length > 0)) {
    tags.add("body_text_document");
  }
  if (tags.size === 0 && paragraphs.length > 0) {
    tags.add("template_projection_ready");
  }
  return Array.from(tags);
}

function storeState(state: AgentState): StoredAgentState {
  return {
    ...state,
    checkpoint_schema_version: CHECKPOINT_SCHEMA_VERSION,
    messages: mapChatMessagesToStoredMessages(state.messages)
  };
}

function restoreStoredState(state: StoredAgentState | undefined): AgentState | undefined {
  if (!state) {
    return undefined;
  }
  return {
    ...state,
    checkpoint_schema_version: CHECKPOINT_SCHEMA_VERSION,
    docx_patch_ledger: state.docx_patch_ledger ?? [],
    pending_materialization: state.pending_materialization ?? false,
    mutation_revision: state.mutation_revision ?? 0,
    last_materialized_revision: state.last_materialized_revision ?? 0,
    messages: mapStoredMessagesToChatMessages(state.messages as never[])
  };
}

function restoreNativeState(channelValues: Record<string, unknown>): AgentState | undefined {
  if (!channelValues || typeof channelValues !== "object") return undefined;
  const messages = channelValues.messages;
  return {
    checkpoint_schema_version: Number(channelValues.checkpoint_schema_version ?? CHECKPOINT_SCHEMA_VERSION),
    messages: Array.isArray(messages) ? restoreNativeMessages(messages) : [],
    mode: channelValues.mode as RuntimeMode | undefined,
    document_path: typeof channelValues.document_path === "string" ? channelValues.document_path : undefined,
    output_path: typeof channelValues.output_path === "string" ? channelValues.output_path : undefined,
    semantic_tags: Array.isArray(channelValues.semantic_tags) ? channelValues.semantic_tags as string[] : [],
    executed_patch_keys: Array.isArray(channelValues.executed_patch_keys) ? channelValues.executed_patch_keys as string[] : [],
    diagnostics: Array.isArray(channelValues.diagnostics) ? channelValues.diagnostics as AgentState["diagnostics"] : [],
    artifact_refs: Array.isArray(channelValues.artifact_refs) ? channelValues.artifact_refs as AgentState["artifact_refs"] : [],
    docx_patch_ledger: Array.isArray(channelValues.docx_patch_ledger) ? channelValues.docx_patch_ledger as AgentState["docx_patch_ledger"] : [],
    pending_materialization: Boolean(channelValues.pending_materialization),
    mutation_revision: Number(channelValues.mutation_revision ?? 0),
    last_materialized_revision: Number(channelValues.last_materialized_revision ?? 0),
    docx_validation_report: channelValues.docx_validation_report as AgentState["docx_validation_report"],
    projection_intent: channelValues.projection_intent as AgentState["projection_intent"],
    template_config: channelValues.template_config as AgentState["template_config"]
  };
}

function restoreNativeMessages(messages: unknown[]): BaseMessage[] {
  if (messages.every((message) => message && typeof message === "object" && "_getType" in message)) return messages as BaseMessage[];
  return mapStoredMessagesToChatMessages(messages as never[]);
}

function defaultOutputPath(documentPath: string): string {
  const parsed = path.parse(documentPath);
  return path.join(parsed.dir, `${parsed.name}.phase3${parsed.ext}`);
}

function extractReply(messages: BaseMessage[]): string {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message instanceof AIMessage) {
      if (typeof message.content === "string" && message.content.trim()) {
        return message.content;
      }
      if (Array.isArray(message.content)) {
        return message.content.map((item) => (typeof item === "string" ? item : JSON.stringify(item))).join("\n");
      }
    }
  }
  return "";
}

function extractModelDiagnostics(message: BaseMessage): AgentState["diagnostics"] {
  if (!(message instanceof AIMessage)) {
    return [];
  }
  const diagnostics = message.additional_kwargs?.runtime_diagnostics ?? message.additional_kwargs?.phase3_diagnostics;
  if (!Array.isArray(diagnostics)) {
    return [];
  }
  return diagnostics.filter(
    (entry): entry is AgentState["diagnostics"][number] =>
      typeof entry === "object" && entry !== null && typeof (entry as { stage?: unknown }).stage === "string"
  );
}

function diagnosticsSince(all: AgentState["diagnostics"], historical: AgentState["diagnostics"]): AgentState["diagnostics"] {
  return all.slice(Math.min(historical.length, all.length));
}

function uniqueArtifactRefs(artifacts: AgentState["artifact_refs"]): AgentState["artifact_refs"] {
  const seen = new Set<string>();
  return artifacts.filter((artifact) => {
    const key = `${artifact.kind}:${artifact.path}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function isGraphRecursionLimitError(error: unknown): boolean {
  return error instanceof Error && /Recursion limit/i.test(error.message);
}
