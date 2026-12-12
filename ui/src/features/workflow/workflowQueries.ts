import { queryOptions } from "@tanstack/react-query";

import {
  getFlow,
  getListFlowsQueryOptions,
  listAllFlowSchedules,
  listFlowSchedules,
  listFlows,
} from "@/client/flow/flow";
import type { PagePrefetchRequest } from "@/lib/router/prefetch";

/*
 * The flow queries of the Workflow page and the workflow editor, shared by the pages and their
 * route loaders so a prefetch fills exactly the keys the pages read. Invalidations match these
 * keys by prefix (`["flows"]`, `["flow", name]`, `["flow-schedules"]`). This module stays free
 * of components: the route loaders import it into the routes' entry chunks.
 */

const WITH_ARCHIVED = { include_archived: true } as const;

/** Every flow of the project, archived ones included; the Workflow page filters them itself. */
export function flowListQueryOptions() {
  return queryOptions({
    queryKey: ["flows", WITH_ARCHIVED] as const,
    queryFn: () => listFlows(WITH_ARCHIVED),
  });
}

/** The schedules of every flow, as the Workflow page's schedules section lists them. */
export function allFlowSchedulesQueryOptions() {
  return queryOptions({
    queryKey: ["flow-schedules"] as const,
    queryFn: () => listAllFlowSchedules(),
  });
}

/** One saved flow, as an editor pane loads it; no request is made without a name. */
export function flowQueryOptions(name: string | null) {
  return queryOptions({
    queryKey: ["flow", name] as const,
    queryFn: () => getFlow(name ?? ""),
    enabled: Boolean(name),
  });
}

/** The schedules of one flow. */
export function flowSchedulesQueryOptions(name: string) {
  return queryOptions({
    queryKey: ["flow-schedules", name] as const,
    queryFn: () => listFlowSchedules(name),
  });
}

/** The first queries of the Workflow page: the flow list and the schedules of every flow. */
export function prefetchWorkflowListPage({ queryClient }: PagePrefetchRequest): Promise<unknown> {
  return Promise.all([
    queryClient.prefetchQuery(flowListQueryOptions()),
    queryClient.prefetchQuery(allFlowSchedulesQueryOptions()),
  ]);
}

/**
 * The first queries of the workflow editor: the flow it opens, the flow `?split=` opens beside
 * it, the Explorer's flow list, and the schedules of the opened flow.
 */
export function prefetchWorkflowEditorPage(
  { queryClient, searchParams }: PagePrefetchRequest,
  name: string,
): Promise<unknown> {
  const split = searchParams.get("split");
  return Promise.all([
    queryClient.prefetchQuery(flowQueryOptions(name)),
    split && split !== name ? queryClient.prefetchQuery(flowQueryOptions(split)) : undefined,
    queryClient.prefetchQuery(getListFlowsQueryOptions(WITH_ARCHIVED)),
    queryClient.prefetchQuery(flowSchedulesQueryOptions(name)),
  ]);
}
