import type { TimeseriesInvestigationContext } from "./investigation-context.js";

/**
 * The QDash context a pi session or connection scope carries. It lives in its own leaf module so
 * the connection scope can type its context without importing `qdash-context.ts`, which itself
 * depends on the connection modules.
 */
export type QDashContextState = {
  profile?: string;
  chipId?: string;
  agentSessionId?: string;
  qid?: string;
  couplingId?: string;
  taskName?: string;
  lastExecutionId?: string;
  lastTaskId?: string;
  investigation?: TimeseriesInvestigationContext;
};
