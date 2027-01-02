import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import type { ExecutionListContext } from "@/lib/executionArea";

import { EXECUTION_SEARCH_DEFAULTS, executionViewSearchShape } from "./useExecutionUrlState";

/** The views of an execution page: its task graph, chip topology, parameters and details. */
export type ExecutionTab = "flow" | "topology" | "parameters" | "details";

const EXECUTION_TABS = ["flow", "topology", "parameters", "details"] as const;

/** The values an execution page's URL leaves out: the route strips them. */
export const EXECUTION_DETAIL_SEARCH_DEFAULTS = {
  ...EXECUTION_SEARCH_DEFAULTS,
  tab: "flow",
  call: "",
  target: "",
  q: "",
  failed: false,
} as const;

/** A text the URL may leave out; a repeated or missing value reads as none. */
const searchText = z.string().catch("");

/** A flag written `true` or `1`. A missing or any other value reads as false. */
const searchSwitch = z
  .union([z.boolean(), z.stringbool({ truthy: ["true", "1"], falsy: ["false", "0"] })])
  .catch(false);

/**
 * An execution page's URL: the Executions list view it was opened from, to link back to, and
 * what is being looked at on the page: the open tab, the call and target selected on both the
 * Flow and Topology tabs, and the matrix filter. A missing or invalid value reads as its default.
 */
export const executionDetailSearchSchema = z.object({
  ...executionViewSearchShape,
  tab: z.enum(EXECUTION_TABS).catch(EXECUTION_DETAIL_SEARCH_DEFAULTS.tab),
  call: searchText,
  target: searchText,
  q: searchText,
  failed: searchSwitch,
});

type ExecutionDetailSearch = z.output<typeof executionDetailSearchSchema>;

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

export interface ExecutionDetailExplorerState {
  tab: ExecutionTab;
  /** The graph node of the selected call, shared by the Flow and Topology tabs; null for none. */
  call: string | null;
  /** The selected qubit or coupling, shared by the Flow and Topology tabs; null for none. */
  target: string | null;
  /** The matrix filter typed on the Flow tab. */
  query: string;
  /** Whether the matrix keeps only the failed qubits. */
  failedOnly: boolean;
  setTab: (tab: ExecutionTab) => void;
  setCall: (call: string | null) => void;
  setTarget: (target: string | null) => void;
  setQuery: (query: string) => void;
  setFailedOnly: (failedOnly: boolean) => void;
}

/**
 * What is being looked at on an execution page, kept in the URL so reload and a shared link
 * restore it and so the Flow and Topology tabs look at the same call and target. Every change
 * replaces the current history entry: a selection or filter is not a page of its own.
 */
export function useExecutionDetailExplorerState(): ExecutionDetailExplorerState {
  const { tab, call, target, q, failed } = executionDetailRoute.useSearch();
  const navigate = executionDetailRoute.useNavigate();

  const update = useCallback(
    (changes: Partial<ExecutionDetailSearch>) =>
      void navigate({
        search: (prev) => ({ ...prev, ...changes }),
        replace: true,
        hash: true,
        resetScroll: false,
      }),
    [navigate],
  );

  return {
    tab,
    call: call || null,
    target: target || null,
    query: q,
    failedOnly: failed,
    setTab: useCallback((next: ExecutionTab) => update({ tab: next }), [update]),
    setCall: useCallback((next: string | null) => update({ call: next ?? "" }), [update]),
    setTarget: useCallback((next: string | null) => update({ target: next ?? "" }), [update]),
    setQuery: useCallback((next: string) => update({ q: next }), [update]),
    setFailedOnly: useCallback((next: boolean) => update({ failed: next }), [update]),
  };
}
