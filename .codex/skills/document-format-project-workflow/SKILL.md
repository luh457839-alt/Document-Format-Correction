---
name: document-format-project-workflow
description: Use when working in the Document Format Correction repository on implementation, refactoring, fixes, verification, review, handoff, or LangChain/LangGraph runtime, agent, tool, state graph, checkpoint, streaming, diagnostics, or DOCX formatting tasks that must preserve project construction records and avoid reinventing framework mechanisms.
---

# Document Format Project Workflow

## Core Rule

Keep every meaningful project change auditable, and treat this repository as a LangChain/LangGraph project. Before implementation, record the construction target. During implementation, prefer existing LangChain/LangGraph mechanisms over custom agent orchestration, protocol glue, state machines, retries, tool schemas, or persistence. After implementation, record what changed and how it was verified.

Use these project documents:

- Construction log: `docs/施工目标与变更记录.md`
- Review log: `docs/review问题与缺陷记录.md`

## Construction Workflow

1. Read the latest relevant entries in both logs before changing files.
2. Append a new construction entry before implementation with status `planned`.
3. Include the goal, scope, intended files or subsystems, validation plan, and known constraints.
4. Implement the change.
5. Update the same construction entry to status `completed`, `blocked`, or `partial`.
6. Record the actual implementation, changed files, verification commands, results, and residual risks.
7. If defects or risks are found while implementing, also append them to the review log.

Do not make tracked code or documentation changes for implementation work without a matching construction entry.

## Environment Reference

Treat local conda environments as references, not project requirements. Prefer the repository's scripts, package manifests, `.venv` workflow, and documented build/test commands when they exist.

Current verified local context on 2026-06-06:

- `launch_gui.bat` uses `CONDA_ENV_NAME=Agent` as its fallback GUI runtime environment when `.venv` is absent.
- `conda --no-plugins info --envs --json` showed `Agent` and `LLM_env` among available environments.
- A conda environment named `LLM_Agent` was not present in the verified environment list.

Rules:

- Do not assume `LLM_Agent` exists unless the current machine confirms it.
- If a Python/GUI task depends on conda, check the launcher or run `conda --no-plugins info --envs --json` before documenting or changing the environment name.
- Mention `Agent` / `LLM_env` only as local reference points. Do not make new code, tests, or documentation fail when these names are absent unless the user explicitly asks for an environment-specific change.
- If environment behavior matters, record the observed environment name and command output in the construction entry.

## Current Runtime Boundaries

Current verified repository shape on 2026-09-08:

- `src/python/` is the only active Python host for the desktop GUI, local Web API, and bridge layer.
- Ordinary chat/session requests use `src/python/api/ts_agent_bridge.py` and `src/ts/dist/langgraph-ts/runtime/session-cli.js`.
- Workspace `format-runs` use `src/python/api/langgraph_format_bridge.py` and `src/ts/dist/langgraph-ts/runtime/format-cli.js`.
- Template jobs use `src/python/api/template_bridge.py` and `src/ts/dist/langgraph-ts/runtime/template-cli.js`.
- All three CLIs are compiled from `src/langgraph-ts/runtime/` by the `src/ts` build.
- `archive/legacy/` contains historical reference material only and must not be imported or used as a runtime fallback.
- `src/langgraph-ts/` is the current LangGraph runtime source tree.
- `src/ts/` is the TypeScript package/build harness. Do not describe `src/ts/src` as a current source directory unless it is reintroduced.
- `src/frontend/` is the current desktop frontend source tree.

Rules:

- Do not add runtime imports, launch paths, or fallback behavior that points into `archive/legacy/`.
- Keep session, format, and template external JSON compatibility while routing document work through the shared graph and document kernel.
- Startup checks should compare `src/langgraph-ts/` against `src/ts/dist/langgraph-ts/`, not a removed `src/ts/src` tree.
- If new Python host files become required at runtime, place them under `src/python/` and cover their clean-build CLI dependencies in launcher tests.

## LangChain/LangGraph Development Rules

This project should use framework primitives first. Custom code is acceptable only when it protects DOCX semantics, bridges project-specific APIs, or expresses behavior that LangChain/LangGraph does not provide.

### Choose the Framework Primitive

| Need | Prefer | Avoid |
| --- | --- | --- |
| Standard model-agent-tool loop | LangChain `createAgent` or existing model adapter patterns | Hand-written loops that duplicate tool dispatch, message normalization, or stop conditions |
| Explicit workflow, branches, retries, materialization gates | LangGraph `StateGraph` nodes, edges, reducers, conditional routing | Ad hoc nested control flow spread across bridges or UI handlers |
| Durable multi-step runtime | LangGraph checkpoint/persistence APIs | Home-grown session snapshots unless they are compatibility shims |
| Human review or approval point | LangGraph interrupt / human-in-the-loop patterns | Polling flags or custom pause/resume protocols |
| Tool execution | LangChain tools with typed schemas and existing `write_document` contracts | Free-form JSON parsing or untyped tool arguments |
| Structured model output | LangChain structured output / schema strategy | Regex parsing model text when schema output can express the contract |
| Cross-cutting model behavior | LangChain middleware | Duplicated wrappers around every model call |
| User-visible progress | LangGraph streaming/events plus runtime diagnostics | Separate status machines that can drift from graph state |

### Runtime Boundary Rules

- Keep LangGraph runtime state as the source of truth for graph execution: messages, mode, document bundle, diagnostics, artifact refs, and checkpointable state.
- Keep Python/Web API bridges thin: validate inputs, call the compiled CLI/runtime, preserve errors/diagnostics, and translate response shape. Do not reimplement agent routing or tool semantics in Python.
- Keep frontend polling and job registries as transport/status adapters. They may aggregate diagnostics, but they must not infer runtime success from file readability alone.
- Preserve ordinary chat/session compatibility separately from format-runs or template jobs. Do not migrate all bridges just because one workflow needs current runtime diagnostics.
- For DOCX writes, route changes through the existing runtime/tooling pipeline: parse bundle -> target resolution -> patch compilation -> bundle mutation -> materialize -> validation. Do not patch OOXML directly from API handlers.

### Model and Tooling Rules

- Use the existing model factory/provider adapter before adding provider-specific branches.
- Use LangChain message types (`SystemMessage`, `HumanMessage`, `AIMessage`, `ToolMessage`) instead of project-local message shapes inside runtime code.
- Use tool calls and tool artifacts for write effects. Diagnostics should travel with the runtime result, not through side-channel logs.
- Use schemas for model/tool contracts. If a model response needs parsing, first check whether structured output, tool calling, or provider adapter normalization can express it.
- Keep test-only model hooks explicit and gated by environment variables. Never expose them through public Web API contracts.

### StateGraph Rules

- Model each durable step as a named graph node with a clear input/output state update.
- Use reducers for append-only state such as messages, diagnostics, executed patch keys, and artifact refs.
- Use conditional edges for routing by mode or runtime condition. Keep route functions small and test them through graph behavior.
- Emit diagnostics at graph boundaries: model/provider normalization, tool execution, materialization, reconciliation, validation, and recursion/stop-condition failures.
- Use checkpointing when a workflow must survive multiple turns, interrupts, retries, or process restarts.

### Diagnostics and Failure Semantics

- Runtime diagnostics are behavioral evidence. Preserve `error_code`, `stage`, `request_id`, mutation metadata, output path, and validation details.
- Treat no-op writes, materialization failures, reconciliation failures, and validation failures as runtime outcomes from LangGraph, not as Web API guesses.
- A readable DOCX is necessary for download but not sufficient for success. Success requires runtime diagnostics to permit completion.
- When multiple write diagnostics exist, distinguish harmless no-op after a real mutation from a wholly no-op run.

### Before Adding Custom Infrastructure

Ask these questions and record the answer in the construction entry when the change is substantial:

1. Which LangChain or LangGraph primitive already covers this?
2. Why is the existing project wrapper or adapter insufficient?
3. Can this be expressed as a tool, middleware, structured output schema, graph node, reducer, conditional edge, checkpoint, interrupt, or stream event?
4. What project-specific DOCX or Web API invariant requires custom code?
5. What test proves we did not duplicate framework behavior incorrectly?

If the only reason is convenience or unfamiliarity with the framework, read the official docs and use the framework primitive.

## Review Workflow

1. Read the latest construction entry if the review relates to recent work.
2. Inspect the diff and relevant surrounding code.
3. For LangChain/LangGraph work, explicitly check whether the change reinvents framework mechanisms or bypasses runtime diagnostics/state.
4. Report findings first, ordered by severity.
5. Append each valid finding to `docs/review问题与缺陷记录.md`.
6. If there are no blocking findings, append a review entry stating no blocking issue was found and list residual risk.

Use these review statuses:

- `open`
- `accepted`
- `fixed`
- `deferred`
- `won't-fix`

## Handoff Workflow

1. Read both logs.
2. Summarize current tracked and untracked work separately.
3. Include completed validation, missing validation, unresolved review findings, ignored paths, and recommended next steps.
4. For LangChain/LangGraph changes, include which framework primitive is now responsible for runtime behavior and which compatibility paths remain legacy.
5. Do not create new implementation changes during handoff unless the user explicitly asks for implementation.

## Entry Standards

Use append-only records. If a record needs correction, add a short correction line with the current date instead of deleting history.

Each construction entry must include:

- Date/time
- Status
- Goal
- Scope
- Plan
- Implementation notes
- Changed files
- Validation commands and results
- Residual risks

Each review entry must include:

- Date/time
- Review target
- Severity
- Finding
- Evidence
- Recommendation
- Status

## Official References

## Agent Modernization Decisions

The current preferred architecture is layered: LangGraph `StateGraph` owns workflow branching, retries, materialization gates, and checkpointable state; the document-kernel owns DOCX transaction safety; Python bridges validate and translate only; the frontend consumes projections. Checkpointers provide thread-scoped short-term state and resume semantics. The file-backed Store under `agent_workspace/memory/` is the opt-in cross-thread long-term memory boundary. Runtime events are emitted as versioned typed records and may be persisted for audit/replay; they are not a second business-state source.

Use Zod-derived versioned contracts for `RuntimeInput`, diagnostics, outcomes, artifacts, and events. Preserve legacy JSON fields as compatibility projections. Do not allow Python/API handlers to edit OOXML, models to rewrite skills or source, `archive/legacy` to become a runtime fallback, or readable output files to substitute for runtime outcomes. Long-term memory is limited to explicit semantic/episodic records and cannot write skills, source, or original DOCX files.

Use current official docs when framework behavior is uncertain:

- LangChain JS overview: https://docs.langchain.com/oss/javascript/langchain/overview
- LangChain JS agents: https://docs.langchain.com/oss/javascript/langchain/agents
- LangChain JS tools: https://docs.langchain.com/oss/javascript/langchain/tools
- LangChain JS middleware: https://docs.langchain.com/oss/javascript/langchain/middleware
- LangChain JS structured output: https://docs.langchain.com/oss/javascript/langchain/structured-output
- LangGraph JS graph API: https://docs.langchain.com/oss/javascript/langgraph/graph-api
- LangGraph JS persistence: https://docs.langchain.com/oss/javascript/langgraph/persistence
- LangGraph JS streaming: https://docs.langchain.com/oss/javascript/langgraph/streaming
