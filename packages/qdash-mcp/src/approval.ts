/**
 * Approval of one reviewed QDash write (`REVIEWED_WRITE_TOOL_NAMES`) by the MCP client's user,
 * asked through MCP elicitation. The review shares pi-qdash's checks and formats forum drafts for MCP:
 *
 * 1. the validated arguments are snapshot as canonical JSON (`canonicalArgs`); arguments that
 *    are not plain JSON data are refused;
 * 2. `preApprovalProblems` refuses a call QDash would refuse, before anyone is asked;
 * 3. a call that names a stored calibration plan (`needsApprovalPreview`) fetches that plan as the
 *    caller (`resolveCalibrationPlanPreview`); a plan that cannot be shown is refused;
 * 4. the user reviews the exact snapshot and any stored plan, and approves with an
 *    explicit `approve: true`. A client without form elicitation cannot ask, so the write is
 *    refused: no tool argument or model output ever approves one.
 *
 * Only then does the tool run, once, with the frozen snapshot and `HOST_WRITE_APPROVAL_KEY`
 * naming that call (and the plan shown), so pi-qdash's own `requireWriteApproval` checks the
 * same binding again inside the tool.
 */
import {
  cancelledApprovalMessage,
  canonicalArgs,
  unserializableArgsMessage,
  type HostWriteApproval,
} from "@oqtopus-team/pi-qdash/extensions/lib/approval/write-approval.ts";
import { gateDialogMessage } from "@oqtopus-team/pi-qdash/extensions/lib/approval/write-gate.ts";
import {
  needsApprovalPreview,
  resolveCalibrationPlanPreview,
  type ApprovalPreview,
} from "@oqtopus-team/pi-qdash/extensions/lib/approval/calibration-plan-preview.ts";
import { errorText } from "@oqtopus-team/pi-qdash/extensions/lib/connection/errors.ts";
import type { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";
import { preApprovalProblems } from "@oqtopus-team/pi-qdash/extensions/lib/policy/agent-session-policy.ts";

import { errorCodeOf, type ToolCallErrorCode } from "./telemetry.ts";

import { forumReview, isForumCreation } from "./forum-review.ts";

/** What the user is asked to approve: one call with all its arguments. */
export interface WriteApprovalRequest {
  readonly toolName: string;
  /** The complete review: what the write does, the plan it runs, and every argument. */
  readonly message: string;
  readonly signal?: AbortSignal;
}

export type WriteApprovalDecision = { approved: true } | { approved: false; reason: string };

/** Asks the user; resolves with their decision and never treats a failure as approval. */
export type WriteApprover = (request: WriteApprovalRequest) => Promise<WriteApprovalDecision>;

export type ReviewedWrite =
  | {
      ok: true;
      /** The approved snapshot, frozen: the tool runs with exactly these arguments. */
      params: Record<string, unknown>;
      approval: HostWriteApproval;
    }
  | {
      ok: false;
      message: string;
      /** The category of the refusal, for telemetry. */
      code: ToolCallErrorCode;
    };

/** Why a reviewed write was refused on a client that cannot ask its user. */
export function elicitationRequiredMessage(toolName: string): string {
  return (
    `${toolName} was not run: it is a QDash write the user must approve, and this MCP client ` +
    "does not support form elicitation, so the server cannot ask. No argument approves a " +
    "write. Use an MCP client with elicitation, or the QDash web Agent or pi CLI."
  );
}

function deepFrozen<T>(value: T): T {
  if (value !== null && typeof value === "object") {
    for (const item of Object.values(value)) deepFrozen(item);
    Object.freeze(value);
  }
  return value;
}

function refused(message: string, code: ToolCallErrorCode): ReviewedWrite {
  return { ok: false, message, code };
}

/**
 * Ask for approval of `toolName` call `toolCallId` with the validated `params`, as the caller of
 * `connect`. Resolves with the snapshot and host approval to run it with, or why it was refused;
 * nothing is written to QDash here.
 */
export async function approveReviewedWrite(
  toolName: string,
  toolCallId: string,
  params: Record<string, unknown>,
  options: {
    connect(): Promise<QDashConnection>;
    approve?: WriteApprover;
    signal?: AbortSignal;
  },
): Promise<ReviewedWrite> {
  const { signal } = options;
  const canonical = canonicalArgs(params);
  if (canonical === undefined)
    return refused(unserializableArgsMessage(toolName), "validation_error");
  const problems = preApprovalProblems(toolName, JSON.parse(canonical));
  if (problems) return refused(problems, "validation_error");
  // Checked before any plan is fetched: a client that cannot ask costs QDash nothing.
  if (!options.approve) return refused(elicitationRequiredMessage(toolName), "not_approved");
  if (signal?.aborted) return refused(cancelledApprovalMessage(toolName), "cancelled");

  const snapshot = JSON.parse(canonical) as Record<string, unknown>;
  if (toolName === "qdash_create_forum_post") {
    const request = snapshot.request as {
      category?: string;
      parent_id?: string | null;
      title?: string | null;
    };
    if (!request.parent_id && !request.title)
      return refused("A new forum thread requires a title.", "validation_error");
    try {
      const connection = await options.connect();
      if (request.parent_id) {
        const parent = await connection.getForumPost(request.parent_id);
        if (request.category !== undefined && request.category !== parent.category)
          return refused(
            "Replies inherit the parent category. Omit category for a reply.",
            "validation_error",
          );
        request.category = parent.category;
      } else {
        const keys = (await connection.listForumCategories()).map(({ key }) => key);
        const category = request.category ?? "other";
        if (!keys.includes(category))
          return refused(
            `Forum category "${category}" is not active. Active category keys: ${keys.join(", ") || "(none)"}.`,
            "validation_error",
          );
        request.category = category;
      }
    } catch (error) {
      return refused(`${toolName} was not run: ${errorText(error)}`, errorCodeOf(error, signal));
    }
  }

  let preview: ApprovalPreview | undefined;
  if (needsApprovalPreview(toolName, JSON.parse(canonical))) {
    try {
      const connection = await options.connect();
      const fetched = await resolveCalibrationPlanPreview(
        connection.qdash.calibrationRuns,
        JSON.parse(canonical) as Record<string, unknown>,
      );
      preview = deepFrozen(structuredClone(fetched));
    } catch (error) {
      return refused(`${toolName} was not run: ${errorText(error)}`, errorCodeOf(error, signal));
    }
  }
  if (signal?.aborted) return refused(cancelledApprovalMessage(toolName), "cancelled");

  const decision = await options.approve({
    toolName,
    message: isForumCreation(toolName)
      ? forumReview(toolName, snapshot)
      : gateDialogMessage(toolName, canonical, preview),
    ...(signal ? { signal } : {}),
  });
  if (signal?.aborted) return refused(cancelledApprovalMessage(toolName), "cancelled");
  if (!decision.approved) {
    return refused(
      `${toolName} was not run: the user did not approve it (${decision.reason}).`,
      "not_approved",
    );
  }
  return {
    ok: true,
    params: deepFrozen(snapshot),
    approval: { toolCallId, toolName, ...(preview ? { preview } : {}) },
  };
}
