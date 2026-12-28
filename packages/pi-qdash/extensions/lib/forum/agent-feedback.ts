/**
 * How `qdash_give_feedback` works, whatever host runs it. The user's own mode in the project,
 * read from QDash for every call, decides:
 *
 * - `off`: nothing is sent, and the agent is told so;
 * - `ask`: the user approves the redacted report first. A host that cannot ask gets the report
 *   back as a draft to post by hand, and nothing is sent;
 * - `auto`: the report is sent.
 *
 * QDash enforces the mode again. Feedback is a side note to the agent's task, so a decline, a
 * limit, or an unavailable QDash is never an error the agent might work on instead of its task.
 */
import { QDashTransportError, type QDashApi } from "@oqtopus-team/qdash-sdk";

import { throwIfWriteCancelled } from "../connection/abort.js";
import { statusCodeOrStatus } from "../connection/errors.js";
import { DEFAULT_HOST_NAME, HOST_NAME_KEY } from "../connection/host-model.js";
import type { QDashConnection } from "../connection/qdash-connection.js";
import { hostApproved, type WriteApprovalContext } from "../approval/write-approval.js";
import { reviewWrite } from "../approval/write-review.js";
import { redactFeedbackText } from "./feedback-redaction.js";

export const FEEDBACK_TOOL_NAME = "qdash_give_feedback";

/** The deployment's opt-out from feedback. Only `0` and `false` (any case) turn it off. */
export const FEEDBACK_ENV = "QDASH_MCP_FEEDBACK";

/** Whether `env` keeps feedback on (true unless it says `0` or `false`). */
export function feedbackByEnv(env: Readonly<Record<string, string | undefined>>): boolean {
  const value = env[FEEDBACK_ENV]?.trim().toLowerCase();
  return value !== "0" && value !== "false";
}

export const FEEDBACK_CATEGORIES = [
  "bug",
  "missing_capability",
  "confusing_description",
  "ambiguous_response",
  "inefficient_workflow",
  "documentation",
  "feature_request",
] as const satisfies readonly QDashApi.AgentFeedbackCreateCategory[];

/** The API's limits (`AgentFeedbackCreate`), in characters. */
export const FEEDBACK_LIMITS = {
  objective: { min: 5, max: 300 },
  problem: { min: 10, max: 2000 },
  suggestion: { max: 1000 },
  relatedTools: { items: 10, max: 64 },
  clientName: { max: 128 },
  mcpVersion: { max: 64 },
  environment: { max: 128 },
} as const;

/** Longest wait for QDash to record feedback: the agent's own task waits meanwhile. */
export const FEEDBACK_TIMEOUT_SECONDS = 10;

/**
 * Extension-context key of what a host other than pi adds to a feedback call. Only host code
 * builds the context: no tool argument names a client or approves a report.
 */
export const HOST_FEEDBACK_KEY = "qdashFeedbackHost";

export interface FeedbackHost {
  /** The agent client, as `<name>/<version>` or `<name>`. */
  readonly clientName?: string;
  /** The version of the QDash MCP server that ran the tool. */
  readonly mcpVersion?: string;
  /** The session's tool calls before the report: facts about them, no arguments or results. */
  readonly sessionContext?: QDashApi.AgentFeedbackSessionContext;
  /** Show `preview` to the user and resolve with whether they approved it; absent when the host cannot ask. */
  approve?(preview: string, signal?: AbortSignal): Promise<boolean>;
  /** Why the host sends no more reports, or undefined while it does. */
  limitReached?(): string | undefined;
  /** Called right before a report is sent. */
  onSend?(): void;
  /** Called when QDash refused the report `onSend` announced, so nothing was recorded. */
  onRefused?(): void;
  /** Called when the call ends without an error and without a recorded report, with the reason. */
  onNotRecorded?(reason: "not_approved" | "rate_limited" | "forbidden" | { readonly error: unknown }): void;
}

export interface FeedbackParams {
  category: QDashApi.AgentFeedbackCreateCategory;
  objective: string;
  problem: string;
  suggestion?: string;
  related_tools?: string[];
}

interface FeedbackContext extends WriteApprovalContext {
  [HOST_NAME_KEY]?: unknown;
  [HOST_FEEDBACK_KEY]?: FeedbackHost | undefined;
}

const characters = (text: string) => [...text];

/**
 * The request body: every text redacted, trimmed as the API trims it, then cut to the API's
 * limit, since a marker can be longer than what it replaces. `secrets` are the connection's own.
 */
export function feedbackRequest(
  params: FeedbackParams,
  secrets: Iterable<string>,
  ctx?: FeedbackContext,
): QDashApi.AgentFeedbackCreate {
  const known = [...secrets];
  const clean = (text: string | undefined, max: number) =>
    characters(redactFeedbackText(text ?? "", known).trim())
      .slice(0, max)
      .join("");
  const source = ctx?.[HOST_FEEDBACK_KEY];
  const host = ctx?.[HOST_NAME_KEY];
  const suggestion = clean(params.suggestion, FEEDBACK_LIMITS.suggestion.max);
  const clientName = clean(source?.clientName, FEEDBACK_LIMITS.clientName.max);
  const mcpVersion = clean(source?.mcpVersion, FEEDBACK_LIMITS.mcpVersion.max);
  return {
    category: params.category,
    objective: clean(params.objective, FEEDBACK_LIMITS.objective.max),
    problem: clean(params.problem, FEEDBACK_LIMITS.problem.max),
    ...(suggestion ? { suggestion } : {}),
    related_tools: (params.related_tools ?? [])
      .map((tool) => clean(tool, FEEDBACK_LIMITS.relatedTools.max))
      .filter((tool) => tool !== ""),
    ...(clientName ? { client_name: clientName } : {}),
    ...(mcpVersion ? { mcp_version: mcpVersion } : {}),
    environment: clean(typeof host === "string" ? host : DEFAULT_HOST_NAME, FEEDBACK_LIMITS.environment.max),
    ...(source?.sessionContext ? { session_context: source.sessionContext } : {}),
  };
}

/** Refuse a report QDash would refuse, before anyone is asked and before it counts as sent. */
function requireCompleteReport(request: QDashApi.AgentFeedbackCreate): void {
  for (const field of ["objective", "problem"] as const) {
    const { min } = FEEDBACK_LIMITS[field];
    if (characters(request[field]).length < min) {
      throw new Error(`${field} must hold at least ${min} characters besides surrounding whitespace.`);
    }
  }
}

const CONTINUE = `This does not affect your task: continue it, and do not call ${FEEDBACK_TOOL_NAME} again about this.`;

/** What the agent reads when its feedback was not recorded, for `reason`. */
export function feedbackSkippedMessage(reason: string): string {
  return `Feedback was not recorded: ${reason}. ${CONTINUE}`;
}

/**
 * Why QDash did not take the feedback (not allowed, a rate limit, a server error, a timeout, or
 * no connection), or undefined for an error the caller should see, such as invalid arguments.
 */
export function feedbackUnavailableReason(error: unknown): string | undefined {
  const status = statusCodeOrStatus(error);
  if (status === 403) return "QDash does not allow it for this user in this project";
  if (status === 429) return "QDash's feedback limit is reached";
  if (error instanceof QDashTransportError || (status !== undefined && (status >= 500 || status === 408))) {
    return "QDash did not confirm it";
  }
  return undefined;
}

/** The report as the user reviews it: what is sent, as plain text. */
function reportText(request: QDashApi.AgentFeedbackCreate): string {
  const objective = request.objective.split(/\s+/).join(" ");
  return [
    `Title: [MCP Feedback][${request.category}] ${objective}`,
    `Category: ${request.category}`,
    `Objective: ${request.objective}`,
    `Problem: ${request.problem}`,
    ...(request.suggestion ? [`Suggestion: ${request.suggestion}`] : []),
    ...(request.related_tools?.length ? [`Related tools: ${request.related_tools.join(", ")}`] : []),
  ].join("\n");
}

/** The session's calls as the user reviews them, one per line. */
function sessionText({ recent_calls: calls }: QDashApi.AgentFeedbackSessionContext): string {
  const lines = calls.map((call) => {
    const script = call.source === "code_mode" ? " (from a Code Mode script)" : "";
    const retries = call.retry_count ?? 0;
    return `- ${call.tool}${script}: ${[
      call.error_code ? `${call.outcome} (${call.error_code})` : call.outcome,
      `${call.duration_ms} ms`,
      `${call.response_bytes} bytes`,
      ...(typeof call.truncated === "boolean" ? [call.truncated ? "truncated" : "not truncated"] : []),
      ...(retries > 0 ? [`after ${retries} failed`] : []),
    ].join(", ")}`;
  });
  return ["Your agent's latest QDash tool calls, sent without arguments or results:", ...lines].join("\n");
}

/** What the user approves: the report, what is sent with it, and what posting it does. */
export function feedbackPreview(request: QDashApi.AgentFeedbackCreate): string {
  const client = [request.client_name, request.environment, request.mcp_version].filter(Boolean).join(", ");
  return [
    "Your agent wants to post this feedback about QDash:",
    "",
    reportText(request),
    "",
    ...(request.session_context ? [sessionText(request.session_context), ""] : []),
    `The thread also shows your username and the client (${client}).`,
    "Posting opens a thread in this project's Forum, which every project member can read, and triggers the project's Slack notification for new Forum threads. If the same problem already has an open thread, the report is added there instead.",
  ].join("\n");
}

// Every character that can start Markdown or GFM syntax, as QDash escapes a report's thread
// (src/qdash/api/services/forum/agent_threads.py).
const MARKDOWN_SYNTAX = /[\\`*_{}[\]()<>#+\-.!|~:@&$=]/g;
const ZERO_WIDTH_SPACE = "\u200b";

/**
 * Agent text safe to paste into any Forum thread: no line of it renders as Markdown or HTML, and
 * the zero-width space after each `@` keeps QDash from reading a mention, escaped or not.
 */
function forumSafe(text: string): string {
  return text
    .replace(MARKDOWN_SYNTAX, "\\$&")
    .replaceAll("@", `@${ZERO_WIDTH_SPACE}`)
    .split(/\r?\n/)
    .map((line) => line.trim())
    .join("\n");
}

/** What the agent reads when the user must approve and the host cannot ask them. */
export function feedbackDraft(request: QDashApi.AgentFeedbackCreate): string {
  const objective = request.objective.split(/\s+/).join(" ");
  const section = (heading: string, text: string) => ["", `### ${heading}`, "", forumSafe(text)];
  return [
    "Draft only, nothing was posted: your user approves each report in this project, and this client cannot ask them. Tell them about the draft; they can paste it into a new thread in the project's Forum. Its text is escaped for the Forum, so give it to them unchanged.",
    "",
    `Title: ${forumSafe(`[MCP Feedback][${request.category}] ${objective}`)}`,
    ...section("Objective", request.objective),
    ...section("Problem", request.problem),
    ...(request.suggestion ? section("Suggestion", request.suggestion) : []),
    ...(request.related_tools?.length ? section("Related tools", request.related_tools.join(", ")) : []),
    "",
    "End of the draft. To let agents post without asking, the user can switch their Agent feedback mode to Auto-post in Settings → Agent Integration for this project.",
    CONTINUE,
  ].join("\n");
}

type Approver = (preview: string) => Promise<boolean>;

/** How the host asks the user about this call, or undefined when it cannot. */
function approver(toolCallId: string, ctx: FeedbackContext | undefined, signal?: AbortSignal): Approver | undefined {
  // The host's own approval card already covered exactly this call.
  if (hostApproved(ctx, FEEDBACK_TOOL_NAME, toolCallId)) return async () => true;
  const host = ctx?.[HOST_FEEDBACK_KEY];
  if (host?.approve) return async (preview) => (await host.approve?.(preview, signal)) === true;
  const ui = ctx?.hasUI ? ctx.ui : undefined;
  if (!ui) return undefined;
  return (preview) => reviewWrite({ mode: ctx?.mode, ui }, "Post feedback about QDash?", preview, signal);
}

export type FeedbackOutcome =
  | { kind: "recorded"; response: QDashApi.AgentFeedbackResponse }
  /** Nothing was recorded; `text` tells the agent why and to continue. */
  | { kind: "draft" | "skipped"; text: string };

/** Run one feedback call for `client`'s user; throws only what the agent should see as an error. */
export async function giveFeedback(
  client: Pick<QDashConnection, "getAgentFeedbackPolicy" | "createAgentFeedback" | "secrets">,
  toolCallId: string,
  params: FeedbackParams,
  signal: AbortSignal | undefined,
  hostContext?: object,
): Promise<FeedbackOutcome> {
  const ctx = hostContext as FeedbackContext | undefined;
  const host = ctx?.[HOST_FEEDBACK_KEY];
  const skipped = (
    text: string,
    reason: Parameters<NonNullable<FeedbackHost["onNotRecorded"]>>[0],
  ): FeedbackOutcome => {
    host?.onNotRecorded?.(reason);
    return { kind: "skipped", text: feedbackSkippedMessage(text) };
  };
  if (!feedbackByEnv(process.env)) {
    throw new Error(`${FEEDBACK_TOOL_NAME} is turned off (${FEEDBACK_ENV}). Continue your task without it.`);
  }
  requireCompleteReport(feedbackRequest(params, client.secrets, ctx));
  let sent = false;
  try {
    const { mode } = await client.getAgentFeedbackPolicy(FEEDBACK_TIMEOUT_SECONDS);
    if (mode === "off") return skipped("feedback is turned off for this user in this project", "forbidden");
    // Again: the first request may have signed in, and its token is a secret now.
    const request = feedbackRequest(params, client.secrets, ctx);
    requireCompleteReport(request);
    if (mode === "ask") {
      const approve = approver(toolCallId, ctx, signal);
      if (!approve) {
        host?.onNotRecorded?.("not_approved");
        return { kind: "draft", text: feedbackDraft(request) };
      }
      // Asked only about a report that can still be sent.
      const limit = host?.limitReached?.();
      if (limit) return skipped(limit, "rate_limited");
      if (!(await approve(feedbackPreview(request)))) return skipped("the user did not approve it", "not_approved");
    }
    throwIfWriteCancelled(signal, FEEDBACK_TOOL_NAME);
    const limit = host?.limitReached?.();
    if (limit) return skipped(limit, "rate_limited");
    sent = true;
    host?.onSend?.();
    const response = await client.createAgentFeedback(
      { ...request, approved_by_user: mode === "ask" },
      FEEDBACK_TIMEOUT_SECONDS,
    );
    return { kind: "recorded", response };
  } catch (error) {
    // A 4xx is QDash's word that nothing was recorded; after a 5xx or no answer it may have been.
    const status = statusCodeOrStatus(error);
    if (sent && status !== undefined && status >= 400 && status < 500) host?.onRefused?.();
    const reason = signal?.aborted ? undefined : feedbackUnavailableReason(error);
    if (reason === undefined) throw error;
    return skipped(reason, { error });
  }
}
