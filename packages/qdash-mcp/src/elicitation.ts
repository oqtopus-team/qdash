/**
 * The user's approval of a reviewed write, asked through MCP form elicitation on the request
 * of the tool call. Only an accepted form with `approve: true` approves; a decline, a cancel,
 * an unchecked box, a timeout, a cancelled call, or a failed request is a refusal.
 */
import type { Server } from "@modelcontextprotocol/sdk/server/index.js";
import type { ElicitRequestFormParams, RequestId } from "@modelcontextprotocol/sdk/types.js";

import { isForumCreation } from "./forum-review.ts";
import type { WriteApprover } from "./approval.ts";

/** How long the user has to answer an approval before the write is refused. */
export const APPROVAL_TIMEOUT_MS = 10 * 60 * 1000;

/** The form an approval asks for: one checkbox, unchecked unless the user checks it. */
export const APPROVAL_SCHEMA: ElicitRequestFormParams["requestedSchema"] = {
  type: "object",
  properties: {
    approve: {
      type: "boolean",
      title: "Approve this QDash write",
      description: "Check to run exactly the call shown above. Leave unchecked to refuse it.",
      default: false,
    },
  },
  required: ["approve"],
};

const FORUM_SCHEMA: ElicitRequestFormParams["requestedSchema"] = {
  ...APPROVAL_SCHEMA,
  properties: {
    approve: {
      type: "boolean",
      title: "Approve publication to the QDash forum",
      description: "Submit with this box checked to publish. Uncheck it or cancel to decline.",
      default: true,
    },
  },
};

/**
 * An approver asking the client of `server` within request `requestId`, with every message
 * passed through `scrub`; undefined when the client declared no form elicitation, so that
 * every reviewed write is refused without asking.
 */
export function elicitationApprover(
  server: Server,
  requestId: RequestId,
  scrub: (text: string) => string,
  timeoutMs: number | undefined = APPROVAL_TIMEOUT_MS,
): WriteApprover | undefined {
  if (!server.getClientCapabilities()?.elicitation?.form) return undefined;
  return async ({ toolName, message, signal }) => {
    try {
      const result = await server.elicitInput(
        {
          mode: "form",
          message: scrub(message),
          requestedSchema: isForumCreation(toolName) ? FORUM_SCHEMA : APPROVAL_SCHEMA,
        },
        { relatedRequestId: requestId, timeout: timeoutMs, ...(signal ? { signal } : {}) },
      );
      if (result.action !== "accept") return { approved: false, reason: result.action };
      if (result.content?.approve !== true) return { approved: false, reason: "not approved" };
      return { approved: true };
    } catch {
      return {
        approved: false,
        reason: "the approval request failed, timed out, or was cancelled",
      };
    }
  };
}
