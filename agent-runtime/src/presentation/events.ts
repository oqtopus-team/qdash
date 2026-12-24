/**
 * Pi session events -> NDJSON lines.
 *
 * Pure functions only, so they can be tested without a running agent.
 */

import {
  CLASSIFY_CHAT_TOOL,
  CLASSIFY_LIMITS,
  type ClassificationDetails,
} from "../tools/classify-tool.ts";
import { recordFromDetails, type EvaluateResult } from "../context/evaluate.ts";
import { uiBlockFromDetails, type UiBlockPayload } from "../tools/ui-tool.ts";
import { redactCredentials } from "@oqtopus-team/pi-qdash/extensions/lib/query/credential-redaction.ts";
import triageReportContract from "@oqtopus-team/pi-qdash/extensions/tools/triage-report-contract.json" with { type: "json" };

/** The tokens and cost of one chat turn, summed over every model request it made. */
export interface TurnUsage {
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens?: number;
  cache_write_tokens?: number;
  total_tokens: number;
  cost_usd?: number;
}

export type NdjsonEvent =
  | { type: "tool_start"; name: string; id?: string; args?: unknown }
  | {
      type: "tool_end";
      name: string;
      isError: boolean;
      id?: string;
      /** QDash figure paths the tool fetched, for the chat to show inline. */
      figures?: string[];
      /** What an evaluation tool sent its model, for the chat to show on request. */
      evaluation?: EvaluationSummary;
      /** What `classify` decided, for the chat to show under the step; bounded, never its input. */
      classification?: ClassificationDetails;
      /**
       * The calibration session a successful `qdash_create_calibration_session` call created, read from the tool's
       * own result details (never from the model's arguments or text), for the chat to show.
       */
      calibrationSession?: CreatedCalibrationSession;
      /**
       * The context a successful `qdash_build_execution_triage_context` call assembled (its result's `details.data`),
       * so a diagnosis can keep the evidence it was given; omitted above `MAX_TRIAGE_CONTEXT_BYTES`.
       */
      triageContext?: Record<string, unknown>;
      /**
       * The report a successful `qdash_submit_triage_report` call accepted (its result's `details.triage_report`),
       * so a triage can keep the structured findings; omitted above `MAX_TRIAGE_REPORT_BYTES`.
       */
      triageReport?: Record<string, unknown>;
      /** What a workspace tool printed or answered, for the chat to show under the step; bounded. */
      output?: string;
      /** A command's exit status (`bash`). */
      exitCode?: number;
      /** The tool calls a Code Mode script made, in order; bounded (see `codemodeCallsFromDetails`). */
      codemode_calls?: CodemodeCall[];
      /** How many calls the script made, when `codemode_calls` was capped and lists fewer. */
      codemode_calls_total?: number;
      /** How many of all the script's calls failed, when `codemode_calls` was capped. */
      codemode_calls_failed?: number;
      /**
       * The durable entry of the tool's result, when it has one: it names the call the same way in the original
       * stream of a turn and in every stream that replays it, whatever ID the model gave the call.
       */
      entry_id?: string;
      /**
       * The result was committed before this request's own message, by a run recovered from an earlier request: it
       * belongs to an earlier turn (see `turn_start`).
       */
      before_turn?: true;
    }
  | { type: "text_delta"; delta: string }
  | { type: "thinking_delta"; delta: string }
  /** The model started writing a tool call; its arguments follow as `tool_args_delta` until `tool_start`. */
  | { type: "tool_draft"; name: string; index: number; id?: string }
  /** Text appended to one argument (`path`, such as `["content"]`) of the call being written. */
  | { type: "tool_args_delta"; index: number; path: Array<string | number>; delta: string }
  | { type: "chart"; chart: { data: unknown[]; layout: unknown } }
  /** A read-only UI composed with render_ui: a validated json-render spec and its plain-text fallback. */
  | { type: "ui"; ui: UiBlockPayload }
  | { type: "ask"; ask: unknown }
  | { type: "approval"; approval: unknown }
  /** A change the model proposes to the editor the user has open (propose_code_edit). */
  | { type: "edit"; edit: unknown }
  /**
   * A message the user sent while the answer was written, placed in the transcript as `entry_id`. `answer` is the
   * text of the answer it follows, when it came after the run's last tool round; a new run answers it.
   * `before_turn`: it landed before this request's own message, in a run recovered from an earlier request (the
   * runtime died while the steer was queued), so it belongs to an earlier turn, not after this request's message.
   */
  | {
      type: "steer";
      request_id: string;
      status: "applied";
      entry_id: string;
      text: string;
      answer: string;
      before_turn?: true;
    }
  /** A steer the harness settled without placing: the run failed or was stopped before its next tool round ended. */
  | { type: "steer"; request_id: string; status: "withdrawn"; reason: string }
  /**
   * The turn's own message was placed. What streamed before it belongs to an earlier turn: a run recovered after the
   * runtime died answered a steer of that turn (`before_turn`) first. `answer` is the text that run ended with.
   */
  | { type: "turn_start"; answer: string }
  /**
   * `entry_id`: the durable entry of the answer. `usage`: the tokens and cost of every model request the turn made,
   * when its provider reported them.
   */
  | { type: "done"; text: string; entry_id?: string; usage?: TurnUsage }
  /** A continue found nothing to answer: no request was sent and nothing was added. */
  | { type: "noop"; reason: "nothing_to_answer" }
  | { type: "error"; message: string; code?: "compaction_failed" | "turn_not_started" }
  /** Keepalive while a turn is quiet (long tool calls); carries no content. */
  | { type: "ping" };

/** Tool whose successful result names the calibration session it created. */
export const CREATE_CALIBRATION_SESSION_TOOL = "qdash_create_calibration_session";

/** What the chat learns of a calibration session a tool call created: its ID and chip, nothing else. */
export interface CreatedCalibrationSession {
  calibrationSessionId: string;
  chipId?: string;
}

const CALIBRATION_SESSION_ID = /^[A-Za-z0-9_.:-]{1,200}$/;

/**
 * The calibration session a `qdash_create_calibration_session` result created, when the call succeeded and its
 * details (written by the pi-qdash tool after QDash answered) name it. Anything else yields nothing: another tool,
 * a failed or refused call, or details not shaped like the tool's own.
 */
export function createdCalibrationSessionFromDetails(
  toolName: string | undefined,
  details: Record<string, unknown> | undefined,
  isError: boolean,
): CreatedCalibrationSession | undefined {
  if (isError || toolName !== CREATE_CALIBRATION_SESSION_TOOL || !details) return undefined;
  if (details.tool !== CREATE_CALIBRATION_SESSION_TOOL) return undefined;
  const id = details.calibrationSessionId;
  if (typeof id !== "string" || !CALIBRATION_SESSION_ID.test(id)) return undefined;
  const chipId =
    typeof details.chipId === "string" && details.chipId ? details.chipId.slice(0, 200) : undefined;
  return { calibrationSessionId: id, ...(chipId ? { chipId } : {}) };
}

/** Tool whose successful result carries the execution triage context. */
export const EXECUTION_TRIAGE_TOOL = "qdash_build_execution_triage_context";
/** Largest serialized triage context a tool_end line carries, so one huge result cannot bloat the stream. */
export const MAX_TRIAGE_CONTEXT_BYTES = 200_000;

/**
 * The context a `qdash_build_execution_triage_context` result assembled, when the call succeeded and its details
 * (written by the pi-qdash tool) name the tool and carry the context as an object no larger than
 * `MAX_TRIAGE_CONTEXT_BYTES` serialized. Anything else yields nothing.
 */
export function triageContextFromDetails(
  toolName: string | undefined,
  details: Record<string, unknown> | undefined,
  isError: boolean,
): Record<string, unknown> | undefined {
  if (isError || toolName !== EXECUTION_TRIAGE_TOOL || !details) return undefined;
  if (details.tool !== EXECUTION_TRIAGE_TOOL) return undefined;
  const data = details.data;
  if (!data || typeof data !== "object" || Array.isArray(data)) return undefined;
  let serialized: string;
  try {
    serialized = JSON.stringify(data);
  } catch {
    return undefined;
  }
  if (Buffer.byteLength(serialized, "utf8") > MAX_TRIAGE_CONTEXT_BYTES) return undefined;
  return data as Record<string, unknown>;
}

/** Tool whose successful result carries a triage's structured report. */
export const SUBMIT_TRIAGE_REPORT_TOOL = "qdash_submit_triage_report";
/**
 * Largest triage report a tool_end line carries, as compact JSON in UTF-8: the bound of the shared contract
 * (generated from src/qdash/datamodel/triage_report.py), which the tool and QDash enforce too.
 */
export const MAX_TRIAGE_REPORT_BYTES: number = triageReportContract.limits.maxReportBytes;

/**
 * The report a `qdash_submit_triage_report` result accepted, when the call succeeded and its details (written by the
 * pi-qdash tool) name the tool and carry the report as an object. Credentials under secret-named keys or inside
 * any text are redacted first, and the redacted report must be at most `MAX_TRIAGE_REPORT_BYTES` as compact JSON.
 * Anything else yields nothing; QDash validates the report again before keeping it.
 */
export function triageReportFromDetails(
  toolName: string | undefined,
  details: Record<string, unknown> | undefined,
  isError: boolean,
): Record<string, unknown> | undefined {
  if (isError || toolName !== SUBMIT_TRIAGE_REPORT_TOOL || !details) return undefined;
  if (details.tool !== SUBMIT_TRIAGE_REPORT_TOOL) return undefined;
  const report = details.triage_report;
  if (!report || typeof report !== "object" || Array.isArray(report)) return undefined;
  // The tool redacts its report already; a trusted replacement of it may not, so the stream
  // never carries a credential written into a finding.
  const redacted = redactCredentials(report as Record<string, unknown>);
  let serialized: string;
  try {
    serialized = JSON.stringify(redacted);
  } catch {
    return undefined;
  }
  if (Buffer.byteLength(serialized, "utf8") > MAX_TRIAGE_REPORT_BYTES) return undefined;
  return redacted;
}

/**
 * Suffix for an unanswered submission's `detail`, which carries the provider's
 * error text (HTTP status and body) behind reasons such as `model_error`.
 */
export function formatSettledDetail(detail: unknown): string {
  if (detail === undefined || detail === null || detail === "") return "";
  return `: ${typeof detail === "string" ? detail : JSON.stringify(detail)}`;
}

/**
 * What an evaluation tool (`qcal_evaluate`) sent its model: the exact prompt,
 * so the user can see which reference and context the verdict rests on, and
 * the model that judged.
 */
export interface EvaluationSummary {
  prompt: string;
  /** `provider/modelId` of the judging model. */
  model?: string;
  /** True when no calibration VLM was configured and the conversation's model judged. */
  fallback?: boolean;
  /**
   * The evaluation as a record (what the model saw and answered, the task the
   * figures came from), when the durable wrapper stamped the result. The API
   * stores it as a chat-triggered evaluation.
   */
  record?: EvaluateResult;
}

/** Minimal shape of the session events the stream maps; `ViewEventTranslator` produces them. */
export type SessionEventLike = {
  type: string;
  toolName?: string;
  toolCallId?: string;
  args?: unknown;
  isError?: boolean;
  changes?: ReadonlyArray<{
    type: string;
    delta?: string;
    contentIndex?: number;
    path?: readonly (string | number)[];
    block?: unknown;
  }>;
  result?: { details?: unknown; structuredOutput?: unknown };
  /** `steer_placed`: the steer's request ID, entry, text, and the answer it follows. */
  requestId?: string;
  /** `steer_placed`, `tool_execution_end`: it landed before the turn's own message (see the `steer` NDJSON event). */
  beforeTurn?: boolean;
  entryId?: string;
  text?: string;
  answer?: string;
  entry?: {
    model?: ReadonlyArray<{
      role?: string;
      isError?: boolean;
      details?: unknown;
      content?: unknown;
    }>;
  };
};

/**
 * Tools whose answer the chat shows under the step: the workspace's, and a
 * Code Mode script's output with the tool calls it made. QDash tools answer
 * the model only.
 */
const OUTPUT_TOOLS = new Set(["bash", "read", "write", "edit", "codemode"]);
/** Longest error text of one script tool call in the summary. */
export const MAX_NESTED_ERROR_CHARS = 300;
/** Most script tool calls a tool_end line lists; a longer script keeps its first calls. */
export const MAX_CODEMODE_CALLS = 200;
/** Longest tool name and status of one listed script tool call. */
const MAX_CODEMODE_NAME_CHARS = 200;
const MAX_CODEMODE_STATUS_CHARS = 32;

/** One tool call a Code Mode script made, as the chat lists it. */
export interface CodemodeCall {
  name: string;
  /** Code Mode's own status word, such as `done` or `error`; `unknown` when it gave none. */
  status: string;
  /** Whole milliseconds. */
  durationMs?: number;
  /** The call's error on one line, at most `MAX_NESTED_ERROR_CHARS`. */
  error?: string;
}

/** A Code Mode script's listed calls, with the counts of every call it made. */
export interface CodemodeCallList {
  /** The first `MAX_CODEMODE_CALLS` calls, in order. */
  calls: CodemodeCall[];
  /** How many calls the script made, listed or not. */
  total: number;
  /** How many of all the script's calls failed (status `error`), listed or not. */
  failed: number;
}

/**
 * The tool calls a Code Mode script made, from its result's details
 * (`CodemodeToolDetails.calls`): only the known fields, bounded, at most
 * `MAX_CODEMODE_CALLS`, beside the true counts so a capped list never
 * undercounts. A call without a name is dropped and not counted.
 */
export function codemodeCallsFromDetails(details: unknown): CodemodeCallList | undefined {
  const calls = (details as { calls?: unknown } | undefined)?.calls;
  if (!Array.isArray(calls)) return undefined;
  const out: CodemodeCall[] = [];
  let total = 0;
  let failed = 0;
  for (const call of calls) {
    if (!call || typeof call !== "object") continue;
    const { name, status, durationMs, error } = call as Record<string, unknown>;
    if (typeof name !== "string" || !name) continue;
    total += 1;
    if (status === "error") failed += 1;
    if (out.length >= MAX_CODEMODE_CALLS) continue;
    const state = typeof status === "string" && status ? status : "unknown";
    const why = typeof error === "string" ? error.replace(/\s+/g, " ").trim() : "";
    out.push({
      name: name.slice(0, MAX_CODEMODE_NAME_CHARS),
      status: state.slice(0, MAX_CODEMODE_STATUS_CHARS),
      ...(typeof durationMs === "number" && Number.isFinite(durationMs) && durationMs >= 0
        ? { durationMs: Math.round(durationMs) }
        : {}),
      ...(why ? { error: why.slice(0, MAX_NESTED_ERROR_CHARS) } : {}),
    });
  }
  return out.length ? { calls: out, total, failed } : undefined;
}

/**
 * The tool calls a Code Mode script made, one line each, from its result's
 * details (`CodemodeToolDetails.calls`): status, tool, duration, and error.
 */
export function nestedCallSummary(details: unknown): string | undefined {
  const calls = (details as { calls?: unknown } | undefined)?.calls;
  if (!Array.isArray(calls) || calls.length === 0) return undefined;
  const lines = calls.flatMap((call) => {
    if (!call || typeof call !== "object") return [];
    const { name, status, durationMs, error } = call as Record<string, unknown>;
    if (typeof name !== "string") return [];
    const state = typeof status === "string" ? status : "unknown";
    const time = typeof durationMs === "number" ? ` (${Math.round(durationMs)} ms)` : "";
    const why =
      typeof error === "string" && error
        ? `: ${error.replace(/\s+/g, " ").slice(0, MAX_NESTED_ERROR_CHARS)}`
        : "";
    return [`${state.padEnd(9)} ${name}${time}${why}`];
  });
  if (lines.length === 0) return undefined;
  const failed = calls.filter((call) => (call as { status?: unknown })?.status === "error").length;
  return [`Tool calls: ${lines.length}${failed ? `, ${failed} failed` : ""}`, ...lines].join("\n");
}
/** Longest output a tool_end line carries; the tail, as the model's own window keeps the tail. */
export const MAX_TOOL_OUTPUT_CHARS = 4000;

/**
 * A Code Mode script's printed text followed by its call footer, within
 * `MAX_TOOL_OUTPUT_CHARS`. Each part is bounded on its own so the cut never
 * falls inside the footer, whose `Tool calls:` header the chat looks for: the
 * footer keeps its header and as many whole call lines as fit (leaving the
 * printed text up to half the room), and the printed text keeps its tail.
 */
function codemodeOutput(text: string | undefined, footer: string): string {
  const reserved = text ? Math.min(text.length, MAX_TOOL_OUTPUT_CHARS / 2) + 2 : 0;
  const footerRoom = MAX_TOOL_OUTPUT_CHARS - reserved;
  let kept = footer;
  if (footer.length > footerRoom) {
    const [header, ...lines] = footer.split("\n");
    kept = header;
    for (const line of lines) {
      if (kept.length + 1 + line.length > footerRoom) break;
      kept += `\n${line}`;
    }
  }
  if (!text) return kept;
  const room = MAX_TOOL_OUTPUT_CHARS - kept.length - 2;
  const printed = text.length > room ? `…${text.slice(-(room - 1))}` : text;
  return `${printed}\n\n${kept}`;
}

/**
 * What a workspace tool answered: `bash` reports `{ output, exitCode }` as its
 * structured output, `read`/`write`/`edit` their bounded text. A result the
 * harness wrote itself (blocked, interrupted) has no structured output; its
 * entry's text is shown instead.
 */
function toolOutput(event: SessionEventLike): { output?: string; exitCode?: number } {
  if (!event.toolName || !OUTPUT_TOOLS.has(event.toolName)) return {};
  const structured = event.result?.structuredOutput;
  let text: string | undefined;
  let exitCode: number | undefined;
  if (typeof structured === "string") {
    text = structured;
  } else if (structured && typeof structured === "object" && !Array.isArray(structured)) {
    const record = structured as Record<string, unknown>;
    if (typeof record.output === "string") text = record.output;
    if (typeof record.exitCode === "number") exitCode = record.exitCode;
  }
  if (text === undefined) {
    const content = event.entry?.model?.[0]?.content;
    if (Array.isArray(content)) {
      text = content
        .map((block) =>
          block && typeof block === "object" && (block as { type?: unknown }).type === "text"
            ? String((block as { text?: unknown }).text ?? "")
            : "",
        )
        .join("");
    }
  }
  text = text?.trim();
  if (event.toolName === "codemode") {
    const details = event.result?.details ?? event.entry?.model?.[0]?.details;
    const summary = nestedCallSummary(details);
    if (summary) text = codemodeOutput(text, summary);
  }
  if (text && text.length > MAX_TOOL_OUTPUT_CHARS) text = `…${text.slice(-MAX_TOOL_OUTPUT_CHARS)}`;
  return { ...(text ? { output: text } : {}), ...(exitCode !== undefined ? { exitCode } : {}) };
}

/**
 * Map one Pi session event to zero or more NDJSON events.
 *
 * `done` and `error` are built by the server after `prompt()` settles, not here.
 */
export function toNdjsonEvents(event: SessionEventLike): NdjsonEvent[] {
  if (event.type === "turn_started") return [{ type: "turn_start", answer: event.answer ?? "" }];
  if (event.type === "steer_placed") {
    if (typeof event.requestId !== "string" || typeof event.entryId !== "string") return [];
    return [
      {
        type: "steer",
        request_id: event.requestId,
        status: "applied",
        entry_id: event.entryId,
        text: event.text ?? "",
        answer: event.answer ?? "",
        ...(event.beforeTurn ? { before_turn: true as const } : {}),
      },
    ];
  }
  if (event.type === "message_update") {
    // Text and thinking appends drive the live answer in the chat UI. A tool
    // call being written streams too, so the chat can show code as it is
    // typed; the complete, validated args still arrive with tool_start.
    const out: NdjsonEvent[] = [];
    for (const change of event.changes ?? []) {
      if (change.type === "toolcall_start") {
        const block = change.block as { name?: unknown; id?: unknown } | undefined;
        if (typeof block?.name === "string" && typeof change.contentIndex === "number") {
          out.push({
            type: "tool_draft",
            name: block.name,
            index: change.contentIndex,
            ...(typeof block.id === "string" && block.id ? { id: block.id } : {}),
          });
        }
        continue;
      }
      if (change.type === "toolcall_delta") {
        if (change.delta && typeof change.contentIndex === "number" && Array.isArray(change.path)) {
          out.push({
            type: "tool_args_delta",
            index: change.contentIndex,
            path: [...change.path],
            delta: change.delta,
          });
        }
        continue;
      }
      if (!change.delta) continue;
      if (change.type === "text_delta") out.push({ type: "text_delta", delta: change.delta });
      if (change.type === "thinking_delta") {
        out.push({ type: "thinking_delta", delta: change.delta });
      }
    }
    return out;
  }
  if (event.type === "tool_execution_start") {
    return [
      {
        type: "tool_start",
        name: event.toolName ?? "unknown",
        ...(event.toolCallId ? { id: event.toolCallId } : {}),
        ...(event.args !== undefined ? { args: event.args } : {}),
      },
    ];
  }
  if (event.type === "tool_execution_end") {
    const out: NdjsonEvent[] = [];
    const durableResult = event.entry?.model?.[0];
    const chart =
      chartFromDetails(event.result?.details) ?? chartFromDetails(durableResult?.details);
    if (chart) out.push({ type: "chart", chart });
    const ui =
      uiBlockFromDetails(event.result?.details) ?? uiBlockFromDetails(durableResult?.details);
    if (ui) out.push({ type: "ui", ui });
    // Interactive requests end the turn; the UI renders them as cards.
    const details = (event.result?.details ?? durableResult?.details) as
      | Record<string, unknown>
      | undefined;
    if (details && typeof details === "object") {
      if (details.ask) out.push({ type: "ask", ask: details.ask });
      if (details.approval) out.push({ type: "approval", approval: details.approval });
      if (details.edit) out.push({ type: "edit", edit: details.edit });
    }
    const figures = figuresFromDetails(details);
    const evaluation = evaluationFromDetails(details);
    const classification =
      event.toolName === CLASSIFY_CHAT_TOOL ? classificationFromDetails(details) : undefined;
    const isError = event.isError === true || durableResult?.isError === true;
    const calibrationSession = createdCalibrationSessionFromDetails(
      event.toolName,
      details,
      isError,
    );
    const triageContext = triageContextFromDetails(event.toolName, details, isError);
    const triageReport = triageReportFromDetails(event.toolName, details, isError);
    const codemodeCalls =
      event.toolName === "codemode" ? codemodeCallsFromDetails(details) : undefined;
    out.push({
      type: "tool_end",
      name: event.toolName ?? "unknown",
      ...(figures.length ? { figures } : {}),
      ...(evaluation ? { evaluation } : {}),
      ...(classification ? { classification } : {}),
      ...(calibrationSession ? { calibrationSession } : {}),
      ...(triageContext ? { triageContext } : {}),
      ...(triageReport ? { triageReport } : {}),
      ...toolOutput(event),
      ...(codemodeCalls ? { codemode_calls: codemodeCalls.calls } : {}),
      // Only a capped list needs the true counts; otherwise the list itself gives them.
      ...(codemodeCalls && codemodeCalls.total > codemodeCalls.calls.length
        ? {
            codemode_calls_total: codemodeCalls.total,
            codemode_calls_failed: codemodeCalls.failed,
          }
        : {}),
      isError,
      ...(event.toolCallId ? { id: event.toolCallId } : {}),
      ...(event.entry && typeof event.entryId === "string" ? { entry_id: event.entryId } : {}),
      ...(event.beforeTurn ? { before_turn: true as const } : {}),
    });
    return out;
  }
  return [];
}

/**
 * Figure paths in a pi-qdash figure tool's details: the figure it rendered
 * (`path` with an image media type) and the task's other figures
 * (`figurePaths`). Paths only; the chat fetches them through the QDash API.
 */
function figuresFromDetails(details: Record<string, unknown> | undefined): string[] {
  if (!details) return [];
  const out: string[] = [];
  const mediaType = typeof details.mediaType === "string" ? details.mediaType : "";
  if (typeof details.path === "string" && details.path && mediaType.startsWith("image/")) {
    out.push(details.path);
  }
  if (Array.isArray(details.figurePaths)) {
    for (const path of details.figurePaths) {
      if (typeof path === "string" && path && !out.includes(path)) out.push(path);
    }
  }
  return out;
}

/** The prompt and model an evaluation tool recorded in its details, when it did. */
function evaluationFromDetails(
  details: Record<string, unknown> | undefined,
): EvaluationSummary | undefined {
  if (!details || typeof details.prompt !== "string" || !details.prompt) return undefined;
  const spec = details.model as { provider?: unknown; modelId?: unknown } | undefined;
  const model =
    spec && typeof spec.provider === "string" && typeof spec.modelId === "string"
      ? `${spec.provider}/${spec.modelId}`
      : undefined;
  const host = details.host;
  const record =
    typeof host === "object" && host !== null
      ? recordFromDetails("", details, { mode: "planner" })
      : undefined;
  return {
    prompt: details.prompt,
    ...(model ? { model } : {}),
    ...(details.fallback === true ? { fallback: true } : {}),
    ...(record ? { record } : {}),
  };
}

const CLASSIFICATION_OUTCOMES = new Set<ClassificationDetails["outcome"]>([
  "classified",
  "ambiguous",
  "failed",
]);
/** Longest category name, classifier label or failure reason a tool_end line carries. */
export const MAX_CLASSIFICATION_TEXT_CHARS = 200;

const probability = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1;
const shortText = (value: unknown): string | undefined =>
  typeof value === "string" && value ? value.slice(0, MAX_CLASSIFICATION_TEXT_CHARS) : undefined;

/**
 * The classification `classify` recorded in its details
 * (`details.classification`), when well-formed: only the known fields,
 * bounded.
 */
export function classificationFromDetails(
  details: Record<string, unknown> | undefined,
): ClassificationDetails | undefined {
  const raw = details?.classification;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return undefined;
  const fields = raw as Record<string, unknown>;
  const classifier = shortText(fields.classifier);
  const outcome = fields.outcome as ClassificationDetails["outcome"];
  if (!classifier || !CLASSIFICATION_OUTCOMES.has(outcome)) return undefined;
  const category = shortText(fields.category);
  const reason = shortText(fields.reason);
  const probabilities = Array.isArray(fields.probabilities)
    ? fields.probabilities
        .flatMap((entry) => {
          if (!entry || typeof entry !== "object") return [];
          const name = shortText((entry as Record<string, unknown>).category);
          const value = (entry as Record<string, unknown>).probability;
          return name && probability(value) ? [{ category: name, probability: value }] : [];
        })
        .slice(0, CLASSIFY_LIMITS.maxCategories)
    : [];
  return {
    classifier,
    outcome,
    ...(category ? { category } : {}),
    ...(probability(fields.probability) ? { probability: fields.probability } : {}),
    ...(typeof fields.margin === "number" && Number.isFinite(fields.margin)
      ? { margin: fields.margin }
      : {}),
    ...(probabilities.length ? { probabilities } : {}),
    ...(reason ? { reason } : {}),
  };
}

function chartFromDetails(details: unknown): { data: unknown[]; layout: unknown } | undefined {
  if (!details || typeof details !== "object" || !("chart" in details)) return undefined;
  const chart = details.chart;
  if (!chart || typeof chart !== "object" || !("data" in chart) || !("layout" in chart)) {
    return undefined;
  }
  return chart as { data: unknown[]; layout: unknown };
}

export function encodeLine(event: NdjsonEvent): string {
  return `${JSON.stringify(event)}\n`;
}
