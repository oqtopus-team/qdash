/**
 * Code Mode: a pair of tools, on by default, `qdash_search` and `qdash_execute`, that lets an MCP
 * client run one read-only JavaScript analysis over many QDash reads in a single round trip.
 * Only what the script returns or prints reaches the model, so a large analysis (T1 drift over
 * every qubit and two time windows, say) costs one bounded answer instead of dozens of pages.
 *
 * Scripts run in `@earendil-works/pi-codemode`'s `CodemodeSandbox`: a QuickJS VM compiled to
 * WebAssembly, in its own worker thread, whose only capability is `await tools.<name>(args)`.
 * When that isolation cannot be set up, execution is refused; a script never runs on the host.
 *
 * A script may call only the strict read-only subset of pi-qdash's script-callable tools
 * (`isCodeModeScriptTool`): no write, approval, plan proposal, wait, figure, raw API access, or
 * configuration read. Every call drops the connection arguments, is validated against the
 * tool's own schema, and runs in the caller's connection scope, so a script reads QDash only as
 * its caller, in its caller's project. Each result is pi-qdash's redacted structured data, with
 * the caller's secrets scrubbed again, and every limit breach or failure is an explicit error.
 */
import { randomUUID } from "node:crypto";

import {
  CodemodeSandbox,
  CodemodeSourceError,
  loadQuickJSWasm,
  parseCodemodeSource,
  renderToolSignature,
  type CodemodeJsonSchema,
  type CodemodeResult,
  type CodemodeTool,
  type CodemodeWasmModule,
} from "@earendil-works/pi-codemode";
import { searchCatalog, type DiscoveryCatalog } from "@earendil-works/pi-codemode/discovery";
import { compile, type CoercingValidator, type JsonSchema } from "@earendil-works/pi-schema";
import { formats } from "@earendil-works/pi-schema/formats";
import type { CallToolResult, Tool } from "@modelcontextprotocol/sdk/types.js";
import { runInQDashConnectionScope } from "@oqtopus-team/pi-qdash/extensions/lib/connection/connection-scope.ts";
import { errorText } from "@oqtopus-team/pi-qdash/extensions/lib/connection/errors.ts";
import type { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";
import {
  MAX_NESTED_DATA_BYTES,
  NESTED_PROPOSAL_TOOL_NAMES,
  REMOTE_FIGURE_READ_TOOL_NAMES,
  REMOTE_REFUSED_READ_TOOL_NAMES,
  REMOTE_WAIT_TOOL_NAMES,
  REVIEWED_WRITE_TOOL_NAMES,
  SESSION_GRANTED_WRITE_TOOL_NAMES,
  isNestedReadTool,
  isRemoteReadTool,
  jsonByteLength,
  scriptDataOf,
} from "@oqtopus-team/pi-qdash/extensions/lib/policy/tool-policy.ts";
import {
  runHeadlessQDashTool,
  type QDashToolDefinition,
} from "@oqtopus-team/pi-qdash/extensions/tools/register-tools.ts";

import { argumentProblems, remoteArguments, remoteInputSchema } from "./arguments.ts";
import {
  boundedResult,
  executionAnswer,
  MIN_OUTPUT_BYTES,
  scrubValue,
  wrappedScript,
  type CodeModeCallRecord,
  type LimitBreach,
} from "./code-mode-answer.ts";
import {
  dataTruncated,
  errorCodeOf,
  type ToolCallErrorCode,
  type ToolCallObserver,
} from "./telemetry.ts";

export type { CodeModeCallRecord } from "./code-mode-answer.ts";

/**
 * The opt-out from Code Mode. Both transports offer it by default, as they offer writes; its
 * scripts only read, in a sandbox. Only `0` and `false` (any case) turn it off; anything else,
 * including an unset or empty variable, keeps it.
 */
export const CODE_MODE_ENV = "QDASH_MCP_CODE_MODE";

/** Whether `env` keeps Code Mode on (true unless it says `0` or `false`). */
export function codeModeByEnv(env: Readonly<Record<string, string | undefined>>): boolean {
  const value = env[CODE_MODE_ENV]?.trim().toLowerCase();
  return value !== "0" && value !== "false";
}

export const CODE_MODE_SEARCH_TOOL = "qdash_search";
export const CODE_MODE_EXECUTE_TOOL = "qdash_execute";
export const CODE_MODE_TOOL_NAMES = [CODE_MODE_SEARCH_TOOL, CODE_MODE_EXECUTE_TOOL] as const;

/** Resource limits of `qdash_execute`. Every breach fails the execution explicitly. */
export interface CodeModeLimits {
  /** Largest script source, in UTF-8 bytes. */
  readonly maxCodeBytes: number;
  /** Deadline of a script that sets no `timeoutMs`, including time spent in tools. */
  readonly defaultTimeoutMs: number;
  /** Longest `timeoutMs` a call may ask for; a longer one is refused, not shortened. */
  readonly maxTimeoutMs: number;
  /** Heap of the script's QuickJS VM; allocations beyond it fail as `out of memory`. */
  readonly memoryLimitBytes: number;
  /** Most tool calls one script may make. */
  readonly maxToolCalls: number;
  /** Largest data one tool call may hand the script, as UTF-8 JSON. */
  readonly maxCallResultBytes: number;
  /** Largest data all tool calls of one script may hand it together, as UTF-8 JSON. */
  readonly maxTotalInputBytes: number;
  /**
   * Largest model-visible answer of `qdash_execute`, as UTF-8 JSON, errors included (at least
   * 1024); a larger one is replaced by a bounded error, never sliced.
   */
  readonly maxOutputBytes: number;
  /** Scripts running at once on this server, across all callers and sessions. */
  readonly maxConcurrentExecutions: number;
}

export const DEFAULT_CODE_MODE_LIMITS: CodeModeLimits = Object.freeze({
  maxCodeBytes: 32 * 1024,
  defaultTimeoutMs: 30_000,
  maxTimeoutMs: 60_000,
  memoryLimitBytes: 64 * 1024 * 1024,
  maxToolCalls: 50,
  maxCallResultBytes: MAX_NESTED_DATA_BYTES,
  maxTotalInputBytes: 4 * 1024 * 1024,
  maxOutputBytes: 32 * 1024,
  maxConcurrentExecutions: 4,
});

export interface CodeModeOptions extends Partial<CodeModeLimits> {
  /**
   * Loads the compiled QuickJS WebAssembly module the sandbox runs scripts in (default
   * `loadQuickJSWasm()`, compiled once per process). When it fails, `qdash_execute` refuses to
   * run anything: there is no fallback to host JavaScript.
   */
  readonly loadWasm?: () => Promise<CodemodeWasmModule>;
  /** Worker entry for a bundled host (see pi-codemode's `workerUrl`); default its own. */
  readonly workerUrl?: string | URL;
}

/** How one Code Mode call reaches QDash: the caller's connection and scrubbing. */
export interface CodeModeCallOptions {
  connect(): Promise<QDashConnection>;
  webUrl?: string;
  /**
   * Cancels the call. `qdash_execute` stops the script and aborts every QDash request its tool
   * calls have in flight.
   */
  signal?: AbortSignal;
  scrub(text: string): string;
  /** Told why the call failed, whether its answer left data out, and how each script call ended. */
  observer?: ToolCallObserver;
  /**
   * Receives, scrubbed, a short note as each tool call of a `qdash_execute` script starts and
   * ends: the tool's name, its place among the script's calls, and its status and duration,
   * never its arguments or data. Set only when the client asked for progress; a failing
   * report never fails the call.
   */
  onProgress?(message: string): void;
}

export interface CodeMode {
  /** The listings of `qdash_search` and `qdash_execute`. */
  readonly tools: readonly Tool[];
  /** The tools a script may call, in pi-qdash's registration order. */
  readonly scriptToolNames: readonly string[];
  readonly limits: CodeModeLimits;
  has(name: string): boolean;
  call(name: string, args: unknown, options: CodeModeCallOptions): Promise<CallToolResult>;
}

/** The host name pi-qdash reports for nested calls (`qdash_current_time` names it). */
const CODE_MODE_HOST_NAME = "qdash-mcp";
const SEARCH_DEFAULT_LIMIT = 15;
const SEARCH_MAX_LIMIT = 50;
const SEARCH_MAX_TOOL_NAMES = 50;
const SEARCH_MAX_QUERY_CHARS = 500;

/** Tools a script may never call, whatever another list says. */
const NEVER_IN_SCRIPTS = new Set<string>([
  ...REVIEWED_WRITE_TOOL_NAMES,
  ...SESSION_GRANTED_WRITE_TOOL_NAMES,
  ...NESTED_PROPOSAL_TOOL_NAMES,
  ...REMOTE_WAIT_TOOL_NAMES,
  ...REMOTE_FIGURE_READ_TOOL_NAMES,
  ...REMOTE_REFUSED_READ_TOOL_NAMES,
  ...CODE_MODE_TOOL_NAMES,
]);

/**
 * Whether a Code Mode script may call `name`: an audited script-callable read that remote MCP
 * also offers, and none of the writes, approvals, proposals, waits, figures, or refused reads.
 */
export function isCodeModeScriptTool(name: string): boolean {
  return isNestedReadTool(name) && isRemoteReadTool(name) && !NEVER_IN_SCRIPTS.has(name);
}

/** Read-only and closed: a script only reads QDash as its caller. */
const CODE_MODE_ANNOTATIONS = {
  readOnlyHint: true,
  destructiveHint: false,
  idempotentHint: true,
  openWorldHint: false,
} as const;

function firstSentence(text: string): string {
  const line = text.trim().split("\n", 1)[0] ?? "";
  const sentence = /^(.*?[.!?])(\s|$)/.exec(line)?.[1] ?? line;
  return sentence.length > 200 ? `${sentence.slice(0, 199)}…` : sentence;
}

function errorResult(text: string): CallToolResult {
  return { content: [{ type: "text", text }], isError: true };
}

function compileSchema(schema: unknown): CoercingValidator<unknown> {
  return compile(schema as JsonSchema, { formats, coerce: true, unresolvedRefs: "reject" });
}

interface ScriptTool {
  readonly definition: QDashToolDefinition;
  readonly inputSchema: Record<string, unknown>;
  readonly outputSchema?: CodemodeJsonSchema;
  readonly description: string;
  readonly validator: CoercingValidator<unknown>;
}

function limitsOf(options: CodeModeOptions): CodeModeLimits {
  const limits = { ...DEFAULT_CODE_MODE_LIMITS };
  for (const key of Object.keys(DEFAULT_CODE_MODE_LIMITS) as (keyof CodeModeLimits)[]) {
    const value = options[key];
    if (value === undefined) continue;
    if (!Number.isSafeInteger(value) || value <= 0) {
      throw new Error(`Code Mode limit ${key} must be a positive integer (got ${String(value)})`);
    }
    limits[key] = value;
  }
  if (limits.maxOutputBytes < MIN_OUTPUT_BYTES) {
    throw new Error(`Code Mode maxOutputBytes must be at least ${MIN_OUTPUT_BYTES}`);
  }
  if (limits.defaultTimeoutMs > limits.maxTimeoutMs) {
    throw new Error("Code Mode defaultTimeoutMs must not exceed maxTimeoutMs");
  }
  return limits;
}

/**
 * `promise`'s value, or `{ ok: false }` as soon as `signal` aborts, without waiting for it to
 * settle. The abort listener is removed either way.
 */
async function untilAborted<T>(
  promise: Promise<T>,
  signal: AbortSignal | undefined,
): Promise<{ ok: true; value: T } | { ok: false }> {
  if (!signal) return { ok: true, value: await promise };
  if (signal.aborted) return { ok: false };
  let onAbort: (() => void) | undefined;
  const aborted = new Promise<{ ok: false }>((resolve) => {
    onAbort = () => resolve({ ok: false });
    signal.addEventListener("abort", onAbort, { once: true });
  });
  try {
    return await Promise.race([promise.then((value) => ({ ok: true as const, value })), aborted]);
  } finally {
    if (onAbort) signal.removeEventListener("abort", onAbort);
  }
}

/** The category of a script's own failure, from the kind the sandbox gives it. */
function executionErrorCode(error: { kind: string }): ToolCallErrorCode {
  if (error.kind === "timeout") return "timeout";
  if (error.kind === "aborted") return "cancelled";
  if (error.kind === "sandbox") return "internal_error";
  return "script_error";
}

const ISOLATION_UNAVAILABLE =
  "qdash_execute is unavailable: sandbox isolation (a QuickJS WebAssembly VM in a worker thread) could not be initialized, so no script was run. Code Mode never runs scripts outside that sandbox; use the dedicated QDash tools instead.";

/**
 * The Code Mode tools over pi-qdash's `definitions`. One instance is shared by every caller of
 * a server, so `maxConcurrentExecutions` bounds the whole server.
 */
export function createCodeMode(
  definitions: ReadonlyMap<string, QDashToolDefinition>,
  options: CodeModeOptions = {},
): CodeMode {
  const limits = limitsOf(options);
  const loadWasm = options.loadWasm ?? (() => loadQuickJSWasm());

  const scriptTools = new Map<string, ScriptTool>();
  for (const [name, definition] of definitions) {
    if (!isCodeModeScriptTool(name)) continue;
    scriptTools.set(name, {
      definition,
      inputSchema: remoteInputSchema(definition.parameters) as Record<string, unknown>,
      ...(definition.outputSchema
        ? {
            outputSchema: JSON.parse(JSON.stringify(definition.outputSchema)) as CodemodeJsonSchema,
          }
        : {}),
      description: definition.description,
      validator: compileSchema(definition.parameters),
    });
  }
  const scriptToolNames = [...scriptTools.keys()];
  const catalog: DiscoveryCatalog = {
    namespaces: [],
    tools: [...scriptTools].map(([name, tool]) => ({
      name,
      description: tool.description,
      inputSchema: tool.inputSchema,
      ...(tool.outputSchema !== undefined ? { outputSchema: tool.outputSchema } : {}),
    })),
  };

  const searchSchema: Tool["inputSchema"] = {
    type: "object",
    properties: {
      query: {
        type: "string",
        maxLength: SEARCH_MAX_QUERY_CHARS,
        description: "What the script needs to do, e.g. 'T1 timeseries of every qubit'.",
      },
      toolNames: {
        type: "array",
        items: { type: "string" },
        maxItems: SEARCH_MAX_TOOL_NAMES,
        description: "Tools to show with their whole documentation and TypeScript signature.",
      },
      limit: {
        type: "integer",
        minimum: 1,
        maximum: SEARCH_MAX_LIMIT,
        default: SEARCH_DEFAULT_LIMIT,
        description: "Most search matches to return.",
      },
    },
    additionalProperties: false,
  };
  const executeSchema: Tool["inputSchema"] = {
    type: "object",
    properties: {
      code: {
        type: "string",
        minLength: 1,
        description: `The body of an async JavaScript function (not JSON, no code fence), at most ${limits.maxCodeBytes} bytes.`,
      },
      timeoutMs: {
        type: "integer",
        minimum: 1,
        maximum: limits.maxTimeoutMs,
        description: `Deadline of the whole script, tool calls included (default ${limits.defaultTimeoutMs}).`,
      },
    },
    required: ["code"],
    additionalProperties: false,
  };
  const searchValidator = compileSchema(searchSchema);
  const executeValidator = compileSchema(executeSchema);

  const tools: Tool[] = [
    {
      name: CODE_MODE_SEARCH_TOOL,
      title: "QDash Code Mode Search",
      description: [
        "Find the read-only QDash tools a qdash_execute script can call, with their TypeScript signatures.",
        "Without arguments: an index of every script-callable tool. With query: the best matches. With toolNames: each tool's whole documentation and signature.",
        "Only script-callable read tools are shown; writes, approvals, plan proposals, waits, figures, raw API access, and configuration are never callable from scripts.",
      ].join(" "),
      inputSchema: searchSchema,
      annotations: { title: "QDash Code Mode Search", ...CODE_MODE_ANNOTATIONS },
    },
    {
      name: CODE_MODE_EXECUTE_TOOL,
      title: "QDash Code Mode Execute",
      description: [
        "Use this read-only JavaScript sandbox to filter or aggregate a single large result or combine multiple QDash reads. Return only the requested values or statistics.",
        "The code is the body of an async function: call tools as `const page = await tools.qdash_list_task_results({ chipId, limit: 100, skip })`, filter, join, and count in the script, then `return` a small summary (text() and console.log() also report). Each call resolves to the tool's structured data (the JSON its text summarizes, not truncated) and rejects with an Error on failure.",
        "Look up tools and signatures with qdash_search first. Only script-callable read tools exist in `tools`; there is no fetch, process, require, import, timer, or file access.",
        `Limits: ${limits.maxToolCalls} tool calls, ${limits.maxCallResultBytes} bytes per call result, ${limits.maxTotalInputBytes} bytes of results in total, ${limits.maxOutputBytes} bytes of answer, ${limits.defaultTimeoutMs} ms default deadline (timeoutMs up to ${limits.maxTimeoutMs}). Breaching one fails the call with isError; nothing is cut short silently. Return null, not NaN or Infinity, for a missing value: a non-finite number in the returned value is an error.`,
        "The answer is JSON: { ok, result, output, calls, stats }, where calls lists each tool call's name, status, duration, and bytes; on failure, error and whatever output and calls happened before it.",
      ].join(" "),
      inputSchema: executeSchema,
      annotations: { title: "QDash Code Mode Execute", ...CODE_MODE_ANNOTATIONS },
    },
  ];

  let running = 0;
  /** Admit a worker, or throw. The slot is held until the worker exits, not the result. */
  function acquireWorker(admission: { refused: boolean }): () => void {
    if (running >= limits.maxConcurrentExecutions) {
      admission.refused = true;
      throw new Error("concurrency limit");
    }
    running += 1;
    let released = false;
    return () => {
      if (released) return;
      released = true;
      running -= 1;
    };
  }

  /**
   * The script without its optional `// @options:` line, and its deadline: `timeoutMs`, else
   * the line's `timeout_ms`, else the default. A deadline past `maxTimeoutMs`, both of them at
   * once, or `max_output_tokens` (the answer is bounded by `maxOutputBytes`) is refused.
   */
  function prepareSource(
    source: string,
    requested: number | undefined,
  ): { ok: true; code: string; timeoutMs: number } | { ok: false; message: string } {
    let parsedSource: ReturnType<typeof parseCodemodeSource>;
    try {
      parsedSource = parseCodemodeSource(source);
    } catch (error) {
      if (error instanceof CodemodeSourceError) return { ok: false, message: error.message };
      throw error;
    }
    const { maxOutputTokens, timeoutMs: lineTimeout } = parsedSource.options;
    if (maxOutputTokens !== undefined) {
      return {
        ok: false,
        message: `max_output_tokens is not supported; the answer is bounded by ${limits.maxOutputBytes} bytes.`,
      };
    }
    if (lineTimeout !== undefined && requested !== undefined) {
      return { ok: false, message: "give the deadline once, as timeoutMs or as timeout_ms." };
    }
    const timeoutMs = requested ?? lineTimeout ?? limits.defaultTimeoutMs;
    if (timeoutMs > limits.maxTimeoutMs) {
      return {
        ok: false,
        message: `timeout_ms ${timeoutMs} is more than the ${limits.maxTimeoutMs} ms limit.`,
      };
    }
    return { ok: true, code: parsedSource.code, timeoutMs };
  }

  /** The answer of `qdash_search`, which echoes the caller's query and names: scrubbed. */
  function search(
    args: unknown,
    { scrub, observer }: Pick<CodeModeCallOptions, "scrub" | "observer">,
  ): CallToolResult {
    const parsed = searchValidator.parse(structuredClone(args ?? {}));
    if (!parsed.ok) {
      observer?.failed("validation_error");
      return errorResult(
        scrub(
          `Invalid arguments for ${CODE_MODE_SEARCH_TOOL}:\n${argumentProblems(parsed.errors)}`,
        ),
      );
    }
    const { query, toolNames, limit } = parsed.value as {
      query?: string;
      toolNames?: string[];
      limit?: number;
    };
    const lines: string[] = [];
    const header =
      "Read-only QDash tools a qdash_execute script can call as `await tools.<name>(args)`:";
    if (toolNames && toolNames.length > 0) {
      const unavailable: string[] = [];
      lines.push(header);
      for (const name of [...new Set(toolNames)]) {
        const tool = scriptTools.get(name);
        if (!tool) {
          unavailable.push(name);
          continue;
        }
        lines.push(
          "",
          `## ${name}`,
          tool.description.trim(),
          "",
          "```ts",
          renderToolSignature({
            name,
            inputSchema: tool.inputSchema,
            ...(tool.outputSchema !== undefined ? { outputSchema: tool.outputSchema } : {}),
          }),
          "```",
        );
      }
      if (unavailable.length > 0) {
        lines.push(
          "",
          `Not callable from qdash_execute scripts: ${unavailable.join(", ")}. Scripts reach only the tools qdash_search lists.`,
        );
      }
    } else if (query !== undefined && query.trim() !== "") {
      const matches = searchCatalog(catalog, query, limit ?? SEARCH_DEFAULT_LIMIT);
      if (matches.length === 0) {
        lines.push(
          `No script-callable QDash tool matches "${query}". Call qdash_search without arguments for the index.`,
        );
      } else {
        lines.push(header);
        for (const match of matches) {
          lines.push(
            "",
            `- ${match.name}: ${firstSentence(match.description ?? "")}`,
            `  ${renderToolSignature(match, { inputMaxChars: 1_500 })}`,
          );
        }
        lines.push("", "Ask with toolNames for a tool's whole documentation.");
      }
    } else {
      lines.push(header, "");
      for (const [name, tool] of scriptTools) {
        lines.push(`- ${name}: ${firstSentence(tool.description)}`);
      }
      lines.push(
        "",
        "Ask with query to search, or with toolNames for whole documentation and signatures.",
      );
    }
    return { content: [{ type: "text", text: scrub(lines.join("\n")) }] };
  }

  async function execute(args: unknown, call: CodeModeCallOptions): Promise<CallToolResult> {
    const { scrub, observer } = call;
    const failure = (code: ToolCallErrorCode, text: string): CallToolResult => {
      observer?.failed(code);
      return errorResult(text);
    };
    const parsed = executeValidator.parse(structuredClone(args ?? {}));
    if (!parsed.ok) {
      return failure(
        "validation_error",
        scrub(
          `Invalid arguments for ${CODE_MODE_EXECUTE_TOOL}:\n${argumentProblems(parsed.errors)}`,
        ),
      );
    }
    const { code: source, timeoutMs: requested } = parsed.value as {
      code: string;
      timeoutMs?: number;
    };
    const codeBytes = Buffer.byteLength(source, "utf8");
    if (codeBytes > limits.maxCodeBytes) {
      return failure(
        "code_mode_limit",
        `qdash_execute refused the script: it is ${codeBytes} bytes, more than the ${limits.maxCodeBytes}-byte limit. Nothing was run.`,
      );
    }
    const prepared = prepareSource(source, requested);
    if (!prepared.ok) {
      return failure(
        "validation_error",
        scrub(`qdash_execute refused the script: ${prepared.message} Nothing was run.`),
      );
    }
    const { code, timeoutMs } = prepared;
    if (call.signal?.aborted) {
      return failure(
        "cancelled",
        "qdash_execute was cancelled before the script started. Nothing was run.",
      );
    }

    const records: CodeModeCallRecord[] = [];
    let callCount = 0;
    let inputBytes = 0;
    let breach: LimitBreach | undefined;
    // The message of a failure caused by a full heap; a script cannot guess it.
    const memoryMark = randomUUID();
    const answer = (result: CodemodeResult): CallToolResult => {
      const outOfMemory = !result.ok && result.error.message === memoryMark;
      const answered = executionAnswer(result, records, {
        callCount,
        inputBytes,
        breach,
        outOfMemory,
        scrub,
        limit: limits.maxOutputBytes,
        isolationUnavailable: ISOLATION_UNAVAILABLE,
      });
      if (breach || outOfMemory) observer?.failed("code_mode_limit");
      else if (!result.ok) observer?.failed(executionErrorCode(result.error));
      else if (answered.isError) observer?.failed("code_mode_limit");
      return answered;
    };

    let wasm: CodemodeWasmModule;
    try {
      const loaded = await untilAborted(loadWasm(), call.signal);
      if (!loaded.ok) {
        return answer({
          ok: false,
          error: {
            kind: "aborted",
            message: "the call was cancelled while the sandbox was loading; nothing was run.",
          },
          output: [],
          calls: [],
        });
      }
      wasm = loaded.value;
    } catch (error) {
      return failure("internal_error", `${ISOLATION_UNAVAILABLE} (${scrub(errorText(error))})`);
    }

    const onProgress = call.onProgress;
    const progress = (message: string): void => {
      if (!onProgress) return;
      try {
        onProgress(scrub(message));
      } catch {
        // Progress is advisory; the script goes on without it.
      }
    };
    /** The tool, its place among the script's calls, and how the call ended: no arguments or data. */
    const reportEnd = (record: CodeModeCallRecord, position: number): void => {
      progress(
        `${record.name}: call ${position}/${limits.maxToolCalls} ${record.status} in ${record.durationMs} ms`,
      );
    };
    /** Reports each script call still running, for one the script did not wait for. */
    const unfinished = new Set<() => void>();
    const scope = { connect: call.connect, ...(call.webUrl ? { webUrl: call.webUrl } : {}) };

    const sandboxTools: CodemodeTool[] = [...scriptTools].map(([name, tool]) => ({
      name,
      description: firstSentence(tool.description),
      inputSchema: tool.inputSchema,
      ...(tool.outputSchema !== undefined ? { outputSchema: tool.outputSchema } : {}),
      execute: async (rawArgs, context) => {
        const started = Date.now();
        const record: CodeModeCallRecord = { name, status: "ok", durationMs: 0, bytes: 0 };
        records.push(record);
        callCount += 1;
        const position = callCount;
        /** Report how the call ended, once; `bytes` counts data a limit kept from the script too. */
        const observe = (
          errorCode: ToolCallErrorCode | undefined,
          bytes = 0,
          truncated: boolean | null = null,
        ): void => {
          if (!unfinished.delete(cancelled)) return;
          observer?.nested({
            tool: name,
            ...(errorCode ? { errorCode } : {}),
            durationMs: Date.now() - started,
            responseBytes: bytes,
            truncated,
          });
        };
        const cancelled = () => observe("cancelled");
        unfinished.add(cancelled);
        const fail = (
          status: CodeModeCallRecord["status"],
          message: string,
          code: ToolCallErrorCode,
          bytes = 0,
        ): Error => {
          record.status = status;
          record.error = scrub(message);
          record.durationMs = Date.now() - started;
          reportEnd(record, position);
          observe(code, bytes);
          return new Error(record.error);
        };
        if (callCount > limits.maxToolCalls) {
          const message = `${name} was not called: the script reached the limit of ${limits.maxToolCalls} tool calls.`;
          breach ??= { kind: "call_limit", message };
          throw fail("refused", message, "code_mode_limit");
        }
        if (breach) {
          throw fail("refused", `${name} was not called: ${breach.message}`, "code_mode_limit");
        }
        const remote = remoteArguments(rawArgs);
        if (!remote) {
          throw fail("error", `Arguments of ${name} must be a JSON object.`, "validation_error");
        }
        const valid = tool.validator.parse(structuredClone(remote));
        if (!valid.ok) {
          throw fail(
            "error",
            `Invalid arguments for ${name}:\n${argumentProblems(valid.errors)}`,
            "validation_error",
          );
        }
        // Coercion may add defaults; the connection arguments stay out whatever the schema says.
        const params = remoteArguments(valid.value) ?? {};
        progress(`${name}: call ${position}/${limits.maxToolCalls} started`);
        // The sandbox's own signal (the caller's abort, the deadline, or the script's end), with
        // the caller's: pi-qdash passes it to every QDash request of the call (connection-scope).
        const signal = call.signal
          ? AbortSignal.any([context.signal, call.signal])
          : context.signal;
        let data: unknown;
        try {
          const result = await runInQDashConnectionScope(scope, () =>
            runHeadlessQDashTool(tool.definition, randomUUID(), params, {
              hostName: CODE_MODE_HOST_NAME,
              signal,
            }),
          );
          if ((result as { isError?: unknown }).isError === true) {
            const text = (result.content ?? [])
              .map((block) => (block.type === "text" ? block.text : ""))
              .join("\n");
            throw new Error(text || "the tool reported an error");
          }
          data = scrubValue(scriptDataOf(result), scrub);
        } catch (error) {
          const status = signal.aborted ? "cancelled" : "error";
          throw fail(status, `${name} failed: ${errorText(error)}`, errorCodeOf(error, signal));
        }
        const bytes = jsonByteLength(data);
        record.bytes = bytes;
        if (bytes > limits.maxCallResultBytes) {
          record.bytes = 0;
          const message = `${name} returned ${bytes} bytes of data, more than the ${limits.maxCallResultBytes} bytes a script may receive from one call. Narrow the request (a chip, qubit, task, time range, or limit) or split it into several calls.`;
          breach ??= { kind: "call_result_limit", message };
          throw fail("refused", message, "code_mode_limit", bytes);
        }
        if (inputBytes + bytes > limits.maxTotalInputBytes) {
          record.bytes = 0;
          const message = `${name} returned ${bytes} bytes of data, which would bring the script's tool results to ${inputBytes + bytes} bytes, more than the ${limits.maxTotalInputBytes}-byte total limit.`;
          breach ??= { kind: "input_limit", message };
          throw fail("refused", message, "code_mode_limit", bytes);
        }
        inputBytes += bytes;
        record.durationMs = Date.now() - started;
        reportEnd(record, position);
        observe(undefined, bytes, dataTruncated(data));
        return data;
      },
    }));

    const admission = { refused: false };
    const sandbox = new CodemodeSandbox({
      tools: sandboxTools,
      wasm,
      timeoutMs,
      memoryLimitBytes: limits.memoryLimitBytes,
      acquireWorker: () => acquireWorker(admission),
      ...(options.workerUrl !== undefined ? { workerUrl: options.workerUrl } : {}),
    });
    let result: CodemodeResult;
    try {
      result = await sandbox.execute(
        wrappedScript(code, memoryMark),
        call.signal ? { signal: call.signal } : {},
      );
    } finally {
      await sandbox.close();
      for (const cancelled of [...unfinished]) cancelled();
    }
    if (admission.refused) {
      return failure(
        "code_mode_limit",
        `qdash_execute refused the script: ${limits.maxConcurrentExecutions} Code Mode scripts are already running on this server. Nothing was run; try again shortly or call the tools directly.`,
      );
    }
    // A call left running when the script ended is reported by the sandbox as cancelled.
    for (const [index, sandboxCall] of result.calls.entries()) {
      const record = records[index];
      if (record && sandboxCall.status === "cancelled" && record.status === "ok") {
        record.status = "cancelled";
      }
    }
    return answer(result);
  }

  return {
    tools,
    scriptToolNames,
    limits,
    has: (name) => name === CODE_MODE_SEARCH_TOOL || name === CODE_MODE_EXECUTE_TOOL,
    async call(name, args, call) {
      if (name === CODE_MODE_SEARCH_TOOL) return search(args, call);
      // Every answer of qdash_execute, refusals and errors included, passes this last gate.
      if (name === CODE_MODE_EXECUTE_TOOL) {
        const answer = await execute(args, call);
        const bounded = boundedResult(answer, limits.maxOutputBytes, call.scrub);
        if (bounded.isError && !answer.isError) call.observer?.failed("code_mode_limit");
        // An answer is whole or an error, never cut.
        if (!bounded.isError) call.observer?.truncated(false);
        return bounded;
      }
      return errorResult(call.scrub(`${name} is not a Code Mode tool.`));
    },
  };
}
