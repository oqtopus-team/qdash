/**
 * The pi-qdash tools a remote MCP client may list and call. The definitions and handlers are
 * pi-qdash's own (`collectQDashTools`); which of them are offered is pi-qdash's tool policy
 * (`remoteToolKind`): the audited reads, the waits, the calibration plan proposal, the
 * session-granted writes, and the reviewed writes, each of which runs only after its user
 * approved that call (approval.ts); with `enableWrites: false`, the audited reads only. Feedback
 * about QDash itself (feedback.ts) is offered either way unless `enableFeedback` is false. The
 * server keeps no copy of either.
 * Every other tool name is refused when called, whatever the client sends.
 */
import { randomUUID } from "node:crypto";

import { compile, type CoercingValidator, type JsonSchema } from "@earendil-works/pi-schema";
import { formats } from "@earendil-works/pi-schema/formats";
import type { CallToolResult, Tool, ToolAnnotations } from "@modelcontextprotocol/sdk/types.js";
import type { HostWriteApproval } from "@oqtopus-team/pi-qdash/extensions/lib/approval/write-approval.ts";
import { runInQDashConnectionScope } from "@oqtopus-team/pi-qdash/extensions/lib/connection/connection-scope.ts";
import { errorText } from "@oqtopus-team/pi-qdash/extensions/lib/connection/errors.ts";
import type { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";
import type { FeedbackHost } from "@oqtopus-team/pi-qdash/extensions/lib/forum/agent-feedback.ts";
import {
  FEEDBACK_TOOL_NAMES,
  NESTED_PROPOSAL_TOOL_NAMES,
  REMOTE_READ_TOOL_NAMES,
  REMOTE_WAIT_TOOL_NAMES,
  REVIEWED_WRITE_TOOL_NAMES,
  SESSION_GRANTED_WRITE_TOOL_NAMES,
  isRemoteAllowedTool,
  isRemoteReadTool,
  remoteRefusalMessage,
  remoteToolKind,
  type RemoteToolKind,
} from "@oqtopus-team/pi-qdash/extensions/lib/policy/tool-policy.ts";
import {
  collectQDashTools,
  runHeadlessQDashTool,
  type QDashToolDefinition,
} from "@oqtopus-team/pi-qdash/extensions/tools/register-tools.ts";

import { approveReviewedWrite, type WriteApprover } from "./approval.ts";
import { argumentProblems, remoteArguments, remoteInputSchema } from "./arguments.ts";
import { scrubValue } from "./code-mode-answer.ts";
import {
  CODE_MODE_EXECUTE_TOOL,
  createCodeMode,
  isCodeModeScriptTool,
  type CodeModeOptions,
} from "./code-mode.ts";
import type { FeedbackSession } from "./feedback.ts";
import { safeClientName } from "./metadata.ts";
import { errorCodeOf, resultTruncated, type ToolCallObserver } from "./telemetry.ts";

/** The host name pi-qdash reports for calls of this server (`qdash_current_time` names it). */
export const REMOTE_HOST_NAME = "qdash-mcp";

/** A read or a wait only reads QDash as the caller: no write, no state, no world outside QDash. */
export const READ_ONLY_ANNOTATIONS = {
  readOnlyHint: true,
  destructiveHint: false,
  idempotentHint: true,
  openWorldHint: false,
} as const;

/** The MCP hints of each kind of offered tool. Every tool reaches only QDash. */
export const REMOTE_TOOL_ANNOTATIONS: Readonly<Record<RemoteToolKind, ToolAnnotations>> = {
  read: READ_ONLY_ANNOTATIONS,
  wait: READ_ONLY_ANNOTATIONS,
  // Stores a plan to review later and changes nothing else. Each MCP call gets a fresh tool
  // call ID, so the same arguments sent twice store two plans: not idempotent.
  proposal: {
    readOnlyHint: false,
    destructiveHint: false,
    idempotentHint: false,
    openWorldHint: false,
  },
  // Opens a Forum thread about QDash itself; a repeat counts once more on that thread.
  feedback: {
    readOnlyHint: false,
    destructiveHint: false,
    idempotentHint: false,
    openWorldHint: false,
  },
  session_granted_write: {
    readOnlyHint: false,
    destructiveHint: false,
    idempotentHint: false,
    openWorldHint: false,
  },
  reviewed_write: {
    readOnlyHint: false,
    destructiveHint: true,
    idempotentHint: false,
    openWorldHint: false,
  },
};

// How often a waiting call reports that it still waits, when the client asked for progress.
const DEFAULT_WAIT_PROGRESS_MS = 15_000;

interface RemoteTool {
  readonly definition: QDashToolDefinition;
  readonly listing: Tool;
  readonly validator: CoercingValidator<unknown>;
}

/** The offered tools, by name, in pi-qdash's registration order. */
export interface RemoteToolCatalog {
  readonly tools: readonly Tool[];
  /** Whether the catalog offers writes (`enableWrites`). */
  readonly enableWrites: boolean;
  /** Whether the catalog offers Code Mode's `qdash_search` and `qdash_execute`. */
  readonly enableCodeMode: boolean;
  /** Whether the catalog offers `qdash_give_feedback` (`enableFeedback`). */
  readonly enableFeedback: boolean;
  has(name: string): boolean;
  /** How an offered tool is treated, or undefined for a refused one. */
  kind(name: string): RemoteToolKind | undefined;
  call(name: string, args: unknown, options: RemoteCallOptions): Promise<CallToolResult>;
}

export interface RemoteCallOptions {
  /** The caller's connection, used by every QDash request of the call. */
  connect(): Promise<QDashConnection>;
  /** The QDash web UI address for links in the result (else derived from the API URL). */
  webUrl?: string;
  signal?: AbortSignal;
  /** Applied to every text the result carries, such as an error that quotes the token. */
  scrub(text: string): string;
  /**
   * Asks the user to approve one reviewed write or feedback report (MCP elicitation). Without it
   * every reviewed write is refused, and feedback the user must approve is only drafted.
   */
  approve?: WriteApprover;
  /** The server instance's feedback limit and client; without it feedback is not limited here. */
  feedback?: FeedbackSession;
  /** Told why the call failed, whether its result left data out, and which calls a script made. */
  observer?: ToolCallObserver;
  /**
   * Receives what a running call reports, already scrubbed: a tool's partial results, and for
   * a wait, that it still waits. Set only when the client asked for progress.
   */
  onProgress?(message: string): void;
  /** How often a wait reports that it still waits (default 15 s). */
  waitProgressMs?: number;
}

// A tool name as pi-qdash's guidance writes one: pi-qdash's own, or another pi package's.
const TOOL_REFERENCE = /\b(?:qdash|qcal)_[a-z0-9_]+\b/g;
// pi CLI wording that means nothing to an MCP client.
const PI_ONLY = /\bpi\b|\btool_search\b|\bcode mode\b/i;

/**
 * The `promptGuidelines` of a tool an MCP client can follow: those naming only offered tools
 * and no pi CLI feature. A guideline that sends the model to a refused or another package's
 * tool would only produce failed calls here.
 */
export function remoteGuidelines(
  guidelines: readonly string[] | undefined,
  offered: (name: string) => boolean = isRemoteReadTool,
): string[] {
  return (guidelines ?? [])
    .map((guideline) => guideline.trim())
    .filter(
      (guideline) =>
        guideline.length > 0 &&
        !PI_ONLY.test(guideline) &&
        [...guideline.matchAll(TOOL_REFERENCE)].every(([name]) => offered(name)),
    );
}

const LARGE_READS = new Set([
  "qdash_get_chip_metrics",
  "qdash_get_timeseries",
  "qdash_list_task_results",
]);

/** `description` with the tool's usable guidelines appended as a "Guidance:" list. */
export function describeRemoteTool(
  definition: QDashToolDefinition,
  offered: (name: string) => boolean = isRemoteReadTool,
): string {
  const guidelines = remoteGuidelines(definition.promptGuidelines, offered);
  if (
    LARGE_READS.has(definition.name) &&
    offered(CODE_MODE_EXECUTE_TOOL) &&
    isCodeModeScriptTool(definition.name)
  ) {
    guidelines.unshift(
      "This result can be large. For filtering, ranking, or statistics, prefer qdash_execute even for one call. Call this tool inside the script and return only the requested values or summary.",
    );
  }
  if (guidelines.length === 0) return definition.description;
  return [
    definition.description.trimEnd(),
    "",
    "Guidance:",
    ...guidelines.map((guideline) => `- ${guideline}`),
  ].join("\n");
}

export { remoteArguments, remoteInputSchema };

function errorResult(text: string): CallToolResult {
  return { content: [{ type: "text", text }], isError: true };
}

/** A pi-qdash result as MCP content: its redacted text and image blocks, nothing else. */
function toCallToolResult(
  result: {
    content: ReadonlyArray<{ type: string; text?: string; data?: string; mimeType?: string }>;
  },
  scrub: (text: string) => string,
): CallToolResult {
  const content: CallToolResult["content"] = [];
  for (const block of result.content) {
    if (block.type === "text" && typeof block.text === "string") {
      content.push({ type: "text", text: scrub(block.text) });
    } else if (
      block.type === "image" &&
      typeof block.data === "string" &&
      typeof block.mimeType === "string"
    ) {
      content.push({ type: "image", data: block.data, mimeType: block.mimeType });
    }
  }
  return { content };
}

export interface RemoteCatalogOptions {
  /** Offer the waits, the proposal, and the writes as well (default true; false: read-only). */
  readonly enableWrites?: boolean;
  /**
   * Offer Code Mode (`qdash_search` and `qdash_execute`, code-mode.ts) next to the dedicated
   * tools (default true; false leaves them out). Its scripts read only, whatever
   * `enableWrites` says.
   */
  readonly enableCodeMode?: boolean;
  /**
   * Offer `qdash_give_feedback` (default true; false leaves it out), whatever `enableWrites`
   * says.
   */
  readonly enableFeedback?: boolean;
  /** Code Mode's limits and sandbox loader; read only with `enableCodeMode`. */
  readonly codeMode?: CodeModeOptions;
}

/** The tools a catalog with `options` must find among pi-qdash's definitions. */
function expectedTools(options: RemoteCatalogOptions): string[] {
  const listed: readonly string[] = options.enableWrites
    ? [
        ...REMOTE_READ_TOOL_NAMES,
        ...REMOTE_WAIT_TOOL_NAMES,
        ...NESTED_PROPOSAL_TOOL_NAMES,
        ...SESSION_GRANTED_WRITE_TOOL_NAMES,
        ...REVIEWED_WRITE_TOOL_NAMES,
      ]
    : REMOTE_READ_TOOL_NAMES;
  return [...listed, ...FEEDBACK_TOOL_NAMES].filter((name) => isRemoteAllowedTool(name, options));
}

function partialText(partial: {
  content?: ReadonlyArray<{ type: string; text?: string }>;
}): string {
  return (partial.content ?? [])
    .filter((block) => block.type === "text" && typeof block.text === "string")
    .map((block) => block.text)
    .join("\n")
    .trim();
}

/**
 * Report on `options.onProgress` while `run` goes: each partial result, and for a wait, every
 * `waitProgressMs` that it still waits. A failing report never fails the call.
 */
async function withProgress<T>(
  name: string,
  kind: RemoteToolKind,
  options: RemoteCallOptions,
  run: (
    onUpdate?: (partial: { content?: ReadonlyArray<{ type: string; text?: string }> }) => void,
  ) => Promise<T>,
): Promise<T> {
  const report = options.onProgress;
  if (!report) return run();
  const send = (message: string) => {
    try {
      report(options.scrub(message));
    } catch {
      // Progress is advisory; the call goes on without it.
    }
  };
  const started = Date.now();
  const timer =
    kind === "wait"
      ? setInterval(
          () => send(`${name}: still waiting (${Math.round((Date.now() - started) / 1000)} s)`),
          options.waitProgressMs ?? DEFAULT_WAIT_PROGRESS_MS,
        )
      : undefined;
  timer?.unref?.();
  try {
    return await run((partial) => {
      const text = partialText(partial);
      if (text) send(text);
    });
  } finally {
    if (timer) clearInterval(timer);
  }
}

/** What a feedback call gets from this server: its source, its limit, and a way to ask the user. */
function feedbackHost(toolName: string, options: RemoteCallOptions): FeedbackHost {
  const { approve, feedback, observer, scrub, signal } = options;
  const source = feedback?.source();
  const clientName = safeClientName(source?.clientName, scrub);
  const sessionContext = feedback?.sessionContext();
  return {
    ...(clientName ? { clientName } : {}),
    ...(source?.mcpVersion ? { mcpVersion: source.mcpVersion } : {}),
    // The agent goes on with its task and sees no error; telemetry still tells why.
    onNotRecorded: (reason) => {
      if (signal?.aborted) observer?.failed("cancelled");
      else observer?.failed(typeof reason === "string" ? reason : errorCodeOf(reason.error));
    },
    ...(sessionContext ? { sessionContext } : {}),
    ...(feedback
      ? {
          limitReached: feedback.limitReached,
          onSend: feedback.onSend,
          onRefused: feedback.onRefused,
        }
      : {}),
    ...(approve
      ? {
          approve: async (message: string, signal?: AbortSignal) =>
            (await approve({ toolName, message, ...(signal ? { signal } : {}) })).approved,
        }
      : {}),
  };
}

/**
 * The catalog of the tools pi-qdash registers and its policy lets a remote server offer with
 * `options`. A policy-listed tool pi-qdash does not register fails here, so the two cannot
 * drift apart unnoticed.
 */
export function remoteToolCatalog(
  definitions: ReadonlyMap<string, QDashToolDefinition> = collectQDashTools(),
  options: RemoteCatalogOptions = {},
): RemoteToolCatalog {
  const policy = {
    enableWrites: options.enableWrites !== false,
    enableFeedback: options.enableFeedback !== false,
  };
  for (const name of expectedTools(policy)) {
    if (!definitions.has(name))
      throw new Error(`pi-qdash does not register the remote tool ${name}`);
  }
  const codeMode =
    options.enableCodeMode !== false ? createCodeMode(definitions, options.codeMode) : undefined;
  const allowed = (name: string) =>
    isRemoteAllowedTool(name, policy) || codeMode?.has(name) === true;
  const offered = new Map<string, RemoteTool & { kind: RemoteToolKind }>();
  for (const [name, definition] of definitions) {
    const kind = remoteToolKind(name, policy);
    if (!kind) continue;
    offered.set(name, {
      definition,
      kind,
      listing: {
        name,
        title: definition.label,
        description: describeRemoteTool(definition, allowed),
        inputSchema: remoteInputSchema(definition.parameters),
        annotations: { title: definition.label, ...REMOTE_TOOL_ANNOTATIONS[kind] },
      },
      // The same coercing validation pi applies to a model's call (pi-ai validateToolArguments).
      validator: compile(definition.parameters as JsonSchema, {
        formats,
        coerce: true,
        unresolvedRefs: "reject",
      }),
    });
  }
  const tools = [...offered.values()].map((tool) => tool.listing);
  if (codeMode) tools.push(...codeMode.tools);

  return {
    tools,
    enableWrites: policy.enableWrites,
    enableCodeMode: codeMode !== undefined,
    enableFeedback: policy.enableFeedback,
    has: (name) => offered.has(name) || codeMode?.has(name) === true,
    kind: (name) => (codeMode?.has(name) ? "read" : offered.get(name)?.kind),
    async call(name, args, options) {
      if (codeMode?.has(name)) return codeMode.call(name, args, options);
      const tool = offered.get(name);
      // Fail closed: a refused tool or any unknown name never reaches a handler, and the
      // policy is asked again at call time. The name is the caller's text: it is scrubbed like
      // any other text the result carries.
      const kind = remoteToolKind(name, policy);
      const { observer } = options;
      if (!tool || kind !== tool.kind) {
        observer?.failed("unknown_tool");
        return errorResult(options.scrub(remoteRefusalMessage(name, policy)));
      }
      const remote = remoteArguments(args);
      if (!remote) {
        observer?.failed("validation_error");
        return errorResult(options.scrub(`Arguments of ${name} must be a JSON object.`));
      }
      const parsed = tool.validator.parse(structuredClone(remote));
      if (!parsed.ok) {
        observer?.failed("validation_error");
        return errorResult(
          options.scrub(`Invalid arguments for ${name}:\n${argumentProblems(parsed.errors)}`),
        );
      }
      // Coercion may add defaults; the connection arguments stay out whatever the schema says.
      let params = remoteArguments(parsed.value) ?? {};
      // The text is stored where a project's members read it, not only returned to the caller.
      if (kind === "feedback") {
        params = scrubValue(params, options.scrub) as Record<string, unknown>;
      }
      const toolCallId = randomUUID();
      const scope = {
        connect: options.connect,
        ...(options.webUrl ? { webUrl: options.webUrl } : {}),
      };
      try {
        let hostWriteApproval: HostWriteApproval | undefined;
        if (kind === "reviewed_write") {
          const reviewed = await runInQDashConnectionScope(scope, () =>
            approveReviewedWrite(name, toolCallId, params, {
              connect: options.connect,
              ...(options.approve ? { approve: options.approve } : {}),
              ...(options.signal ? { signal: options.signal } : {}),
            }),
          );
          if (!reviewed.ok) {
            observer?.failed(options.signal?.aborted ? "cancelled" : reviewed.code);
            return errorResult(options.scrub(reviewed.message));
          }
          params = reviewed.params;
          hostWriteApproval = reviewed.approval;
        }
        const result = await runInQDashConnectionScope(scope, () =>
          withProgress(name, kind, options, (onUpdate) =>
            runHeadlessQDashTool(tool.definition, toolCallId, params, {
              hostName: REMOTE_HOST_NAME,
              ...(options.signal ? { signal: options.signal } : {}),
              ...(hostWriteApproval ? { hostWriteApproval } : {}),
              ...(kind === "feedback" ? { feedbackHost: feedbackHost(name, options) } : {}),
              ...(onUpdate ? { onUpdate } : {}),
            }),
          ),
        );
        observer?.truncated(resultTruncated(result));
        return toCallToolResult(result, options.scrub);
      } catch (error) {
        observer?.failed(errorCodeOf(error, options.signal));
        return errorResult(options.scrub(`${name} failed: ${errorText(error)}`));
      }
    },
  };
}
