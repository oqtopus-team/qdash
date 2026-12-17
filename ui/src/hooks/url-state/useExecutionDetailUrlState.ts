import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import type { ExecutionListContext } from "@/lib/executionArea";

import { EXECUTION_SEARCH_DEFAULTS, executionViewSearchShape } from "./useExecutionUrlState";

/** The values an execution page's URL leaves out: the route strips them. */
export const EXECUTION_DETAIL_SEARCH_DEFAULTS = EXECUTION_SEARCH_DEFAULTS;

/** An execution page's URL: the Executions list view it was opened from, to link back to. */
export const executionDetailSearchSchema = z.object(executionViewSearchShape);

const executionDetailRoute = getRouteApi("/_auth/execution/$chipId/$executionId");

/**
 * The Executions list view an execution page links back to: its day, flat list and page. An
 * absent or invalid value is the default, so a page opened from a bookmark links to the plain
 * list.
 */
export function useExecutionListReturn(): Required<Omit<ExecutionListContext, "chip">> {
  const { date, flat, page } = executionDetailRoute.useSearch();
  return { date: date === EXECUTION_SEARCH_DEFAULTS.date ? null : date, flat, page };
}
