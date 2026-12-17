import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import {
  SESSION_RETURN_VIEWS,
  type SessionReturnContext,
  sessionReturnFromQuery,
} from "@/lib/executionArea";

import {
  SESSION_LIST_SEARCH_DEFAULTS,
  sessionListSearchShape,
} from "./useCalibrationSessionListUrlState";
import { EXECUTION_SEARCH_DEFAULTS, executionViewSearchShape } from "./useExecutionUrlState";

/** The values a calibration session page's URL leaves out: the route strips them. */
export const SESSION_RETURN_SEARCH_DEFAULTS = {
  ...SESSION_LIST_SEARCH_DEFAULTS,
  ...EXECUTION_SEARCH_DEFAULTS,
  from: "sessions",
} as const;

/**
 * What a calibration session page reads to link back: the list it came from (`from`) and that
 * list's filters. A page opened without them (a bookmark, a chat or SDK link) links to the plain
 * session list. `page` is the page of whichever list `from` names; `date` and `flat` belong to
 * the Executions list only.
 */
export const sessionReturnSearchSchema = z.object({
  ...sessionListSearchShape,
  ...executionViewSearchShape,
  from: z.enum(SESSION_RETURN_VIEWS).catch(SESSION_RETURN_SEARCH_DEFAULTS.from),
});

const sessionRoute = getRouteApi("/_auth/calibration-sessions/$calibrationSessionId");

/**
 * The list a calibration session page links back to, from its URL: the Executions list or the
 * session list with its filters. Only known parameters with valid values are read, and every
 * link they build stays on an Execution-area route.
 */
export function useSessionReturn(): SessionReturnContext {
  const { chip, date, ...search } = sessionRoute.useSearch();
  return sessionReturnFromQuery({
    ...search,
    chip: chip ?? null,
    date: date === EXECUTION_SEARCH_DEFAULTS.date ? null : date,
  });
}
