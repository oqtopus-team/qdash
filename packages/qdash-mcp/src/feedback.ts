/**
 * `qdash_give_feedback` over MCP: the deployment's opt-out, the user's own (their agent feedback
 * mode in the project), and what one server instance adds to a call. Feedback changes no
 * calibration data, so a read-only server offers it too.
 */
import type { Implementation } from "@modelcontextprotocol/sdk/types.js";
import type { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";
import type { FeedbackHost } from "@oqtopus-team/pi-qdash/extensions/lib/forum/agent-feedback.ts";

export {
  FEEDBACK_ENV,
  feedbackByEnv,
} from "@oqtopus-team/pi-qdash/extensions/lib/forum/agent-feedback.ts";

import type { SessionContext } from "./telemetry.ts";
import { QDASH_MCP_VERSION } from "./version.ts";

/** Most feedback calls one MCP server instance sends to QDash. */
export const MAX_FEEDBACK_CALLS = 3;

/** What one server instance adds to its feedback calls: who reports, and how much it may send. */
export type FeedbackSession = Pick<
  Required<FeedbackHost>,
  "limitReached" | "onSend" | "onRefused"
> & {
  /** The client and server versions; the client is known once it initialized. */
  source(): Pick<FeedbackHost, "clientName" | "mcpVersion">;
  /** The session's calls before the report; undefined when none is known. */
  sessionContext(): SessionContext | undefined;
};

/**
 * The feedback session of a server whose client `clientVersion` names; `sessionContext` tells
 * what it called before.
 */
export function createFeedbackSession(
  clientVersion: () => Implementation | undefined,
  sessionContext: () => SessionContext | undefined = () => undefined,
): FeedbackSession {
  let sent = 0;
  return {
    limitReached: () =>
      sent >= MAX_FEEDBACK_CALLS
        ? `this session already sent ${MAX_FEEDBACK_CALLS} reports`
        : undefined,
    onSend() {
      sent += 1;
    },
    onRefused() {
      sent -= 1;
    },
    sessionContext,
    source() {
      const client = clientVersion();
      const clientName = client?.version ? `${client.name}/${client.version}` : client?.name;
      return { ...(clientName ? { clientName } : {}), mcpVersion: QDASH_MCP_VERSION };
    },
  };
}

/** How long a tool listing waits for the user's mode before it offers the tool anyway. */
const LISTING_POLICY_TIMEOUT_SECONDS = 3;

/**
 * Whether the user of `connect` turned feedback off in the project. An unanswered question
 * keeps the tool listed: a call asks again, and QDash refuses what the mode does not allow.
 */
export async function feedbackTurnedOff(connect: () => Promise<QDashConnection>): Promise<boolean> {
  try {
    const connection = await connect();
    const { mode } = await connection.getAgentFeedbackPolicy(LISTING_POLICY_TIMEOUT_SECONDS);
    return mode === "off";
  } catch {
    return false;
  }
}
