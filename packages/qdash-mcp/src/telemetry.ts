/**
 * What this server records about tool calls: one JSON log line per call, whether or not the agent
 * ever reports feedback, and the latest calls of a session, which `qdash_give_feedback` attaches
 * to a report. A call a Code Mode script makes is an event of its own, so MCP round trips are
 * counted without it.
 *
 * Only facts about a call are recorded: never its arguments, result, script, credentials, or
 * error text. A failure is reduced to one of `ToolCallErrorCode`.
 */
import type { CallToolResult } from "@modelcontextprotocol/sdk/types.js";
import { statusCodeOrStatus } from "@oqtopus-team/pi-qdash/extensions/lib/connection/errors.ts";
import { redactFeedbackText } from "@oqtopus-team/pi-qdash/extensions/lib/forum/feedback-redaction.ts";
import { QDashTransportError, type QDashApi } from "@oqtopus-team/qdash-sdk";

import { QDASH_MCP_VERSION } from "./version.ts";

/** The opt-out from telemetry. Only `0` and `false` (any case) turn it off. */
export const TELEMETRY_ENV = "QDASH_MCP_TELEMETRY";

/** Whether `env` keeps telemetry on (true unless it says `0` or `false`). */
export function telemetryByEnv(env: Readonly<Record<string, string | undefined>>): boolean {
  const value = env[TELEMETRY_ENV]?.trim().toLowerCase();
  return value !== "0" && value !== "false";
}

export type ToolCallErrorCode = QDashApi.AgentFeedbackToolCallErrorCode;

/** What a session remembers and reports of its latest calls. */
export type SessionContext = QDashApi.AgentFeedbackSessionContext;

/** Most calls a session remembers; the API's limit (`AgentFeedbackSessionContext`). */
export const MAX_SESSION_CALLS = 12;
/** The API's largest duration, size, and retry count. */
const MAX_COUNT = 2_147_483_647;
const MAX_CLIENT_NAME_CHARS = 128;
/** How a call of a tool the server does not offer is recorded, whatever its name was. */
export const REFUSED_TOOL = "(refused)";

/** How one tool call ended. */
export interface ToolCallFacts {
  /** The server's own tool name, or `REFUSED_TOOL`. */
  readonly tool: string;
  /** Why the call failed; absent when it succeeded. */
  readonly errorCode?: ToolCallErrorCode;
  readonly durationMs: number;
  /**
   * UTF-8 bytes of the serialized result. For a script's call that a size limit refused, those of
   * the data QDash returned, although the script received none of it.
   */
  readonly responseBytes: number;
  /** Whether the result left data out; null when unknown. */
  readonly truncated: boolean | null;
}

/** What the handler of a call tells the server beyond the call's result. */
export interface ToolCallObserver {
  /**
   * The category of the call's failure, also when its result is no error to the agent, as for
   * feedback that was not recorded.
   */
  failed(code: ToolCallErrorCode): void;
  /** Whether the result left data out. */
  truncated(value: boolean | null): void;
  /** A call of a `qdash_execute` script ended. */
  nested(facts: ToolCallFacts): void;
}

/**
 * The category of a thrown error, from its type and HTTP status and those of its causes. Its
 * message is never read: it may quote data.
 */
export function errorCodeOf(error: unknown, signal?: AbortSignal): ToolCallErrorCode {
  if (signal?.aborted) return "cancelled";
  let current = error;
  for (let depth = 0; depth < 5 && current instanceof Error; depth += 1) {
    const status = statusCodeOrStatus(current);
    if (status === 400 || status === 422) return "validation_error";
    if (status === 401) return "unauthorized";
    if (status === 403) return "forbidden";
    if (status === 404) return "not_found";
    if (status === 408 || status === 504) return "timeout";
    if (status === 429) return "rate_limited";
    if (status !== undefined) return "upstream_error";
    if (current.name === "AbortError") return "cancelled";
    if (/Timeout/.test(current.name)) return "timeout";
    // No response arrived: its cause may say that it timed out.
    if (current instanceof QDashTransportError) {
      const cause = errorCodeOf(current.cause);
      return cause === "timeout" ? cause : "upstream_error";
    }
    current = current.cause;
  }
  return "internal_error";
}

/**
 * Whether `data`, a tool's structured result, leaves data out: it says so (`truncated`,
 * `has_more`, `next_cursor`, `omitted_for_size`), or it is a page whose `total` counts more
 * items than were listed up to its end. Null when it says nothing about it.
 */
export function dataTruncated(data: unknown): boolean | null {
  if (data === null || typeof data !== "object" || Array.isArray(data)) return null;
  const page = data as Record<string, unknown>;
  const flags = [page.truncated, page.has_more].filter((flag) => typeof flag === "boolean");
  // Task result evidence says so at the top or in one of its parts.
  if (flags.includes(true) || [page, ...Object.values(page)].some(omitsForSize)) return true;
  if (typeof page.next_cursor === "string" && page.next_cursor !== "") return true;
  if (flags.length > 0) return false;
  const lists = Object.values(page).filter((value) => Array.isArray(value));
  const [items] = lists;
  if (typeof page.total !== "number" || lists.length !== 1 || !items) return null;
  return page.total > (typeof page.skip === "number" ? page.skip : 0) + items.length;
}

// How pi-qdash ends a JSON answer it cut (toToolResult).
const CUT_TEXT = /\n\.\.\. \[truncated\]$/;

/** Whether a result says which parts it left out to fit its size bound. */
function omitsForSize(value: unknown): boolean {
  if (value === null || typeof value !== "object") return false;
  const omitted = (value as { omitted_for_size?: unknown }).omitted_for_size;
  return Array.isArray(omitted) ? omitted.length > 0 : Boolean(omitted);
}

/** `dataTruncated` of a pi-qdash result, whose text may also have been cut. */
export function resultTruncated(result: {
  content?: ReadonlyArray<{ type: string; text?: string }>;
  details?: unknown;
}): boolean | null {
  if (result.content?.some(({ type, text }) => type === "text" && CUT_TEXT.test(text ?? ""))) {
    return true;
  }
  return dataTruncated((result.details as { data?: unknown } | undefined)?.data);
}

/** UTF-8 bytes of a result's content as JSON. */
export function contentBytes(result: CallToolResult): number {
  return Buffer.byteLength(JSON.stringify(result.content), "utf8");
}

// A run of letters and digits long enough to be a key, or a UUID: no part of a product's name.
const OPAQUE_SEGMENT =
  /[A-Za-z0-9]{32,}|(?=[A-Za-z]*[0-9])(?=[0-9]*[A-Za-z])[A-Za-z0-9]{20,}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/gi;

/**
 * The name a client gave itself, safe to log and to send: a caller may have put anything in it, so
 * it is scrubbed, keeps only the characters of a product name, and loses whatever looks like a
 * token. Undefined when nothing is left.
 */
export function safeClientName(
  name: string | undefined,
  scrub: (text: string) => string,
): string | undefined {
  const redacted = redactFeedbackText(scrub(name ?? ""))
    .replace(/[^A-Za-z0-9 ._/@()[\]+-]+/g, " ")
    .replace(OPAQUE_SEGMENT, "[redacted]");
  return redacted.trim().slice(0, MAX_CLIENT_NAME_CHARS).trim() || undefined;
}

const count = (value: number) => Math.min(Math.max(0, Math.round(value)), MAX_COUNT);

/** Records the calls of one server instance. */
export interface ToolCallTelemetry {
  /** A tool call of the client ended. */
  call(facts: ToolCallFacts, options?: { readonly remember?: boolean }): void;
  /** A tool call of a Code Mode script ended. */
  nestedCall(facts: ToolCallFacts): void;
  /** The session's latest calls, oldest first; undefined without a session or an earlier call. */
  sessionContext(): SessionContext | undefined;
}

/**
 * The telemetry of one server instance: `log` receives a JSON line per call. Only an instance
 * that serves a whole `session` remembers calls. A failure to record never fails a call.
 */
export function createToolCallTelemetry(options: {
  log(line: string): void;
  scrub(text: string): string;
  /** The client's name once it initialized; it stays out of a line when unknown. */
  clientName(): string | undefined;
  session: boolean;
}): ToolCallTelemetry {
  const recent: QDashApi.AgentFeedbackToolCall[] = [];

  function record(source: "mcp" | "code_mode", facts: ToolCallFacts, remember: boolean): void {
    try {
      const { tool, errorCode } = facts;
      const fields = {
        tool,
        outcome: errorCode ? ("error" as const) : ("ok" as const),
        ...(errorCode ? { error_code: errorCode } : {}),
        duration_ms: count(facts.durationMs),
        response_bytes: count(facts.responseBytes),
        truncated: facts.truncated,
      };
      if (remember && options.session) {
        const last = recent.at(-1);
        // Refused names are not kept, so two refused calls may have asked for different tools.
        const retried =
          tool !== REFUSED_TOOL &&
          last?.tool === tool &&
          last.source === source &&
          last.outcome === "error";
        const retries = retried ? (last.retry_count ?? 0) + 1 : 0;
        recent.push({ ...fields, source, retry_count: retries });
        if (recent.length > MAX_SESSION_CALLS) recent.shift();
      }
      const client = safeClientName(options.clientName(), options.scrub);
      options.log(
        JSON.stringify({
          event: source === "mcp" ? "mcp.tool_call" : "mcp.code_mode_nested_call",
          timestamp: new Date().toISOString(),
          mcp_version: QDASH_MCP_VERSION,
          ...(client ? { client_name: client } : {}),
          ...fields,
        }),
      );
    } catch {
      // Telemetry is advisory; the call goes on without it.
    }
  }

  return {
    call: (facts, { remember = true } = {}) => record("mcp", facts, remember),
    nestedCall: (facts) => record("code_mode", facts, true),
    sessionContext: () =>
      recent.length > 0 ? { recent_calls: recent.map((call) => ({ ...call })) } : undefined,
  };
}
