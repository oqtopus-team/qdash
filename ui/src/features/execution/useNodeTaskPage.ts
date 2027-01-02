import { keepPreviousData } from "@tanstack/react-query";

import type { ExecutionGraphNode } from "@/schemas";

import { useBrowseTaskResultList } from "@/hooks/useBrowseQueries";

import {
  nodeStatusCount,
  nodeStatusCounts,
  nodeTaskResultsParams,
  orderedStatuses,
} from "./executionDagGroups";

const NODE_TASK_PAGE_SIZE = 50;

const lastPageOf = (total: number) => Math.max(0, Math.ceil(total / NODE_TASK_PAGE_SIZE) - 1);

/** What a list of a node's tasks shows: one page of those with `status`, or of all when null. */
export interface NodeTaskView {
  status: string | null;
  page: number;
}

/**
 * One page of a graph node's tasks. Only that page is requested, so a call that ran on a thousand
 * qubits opens at once. Mount it once per node, so that one node's tasks never stand in for
 * another's while they load. `executionId` is the one the graph names, not a flow-run alias of it.
 */
export function useNodeTaskPage(
  executionId: string,
  node: ExecutionGraphNode,
  view: NodeTaskView,
  pollInterval: number | false,
) {
  // A status no task has any longer, after the graph refreshed, shows every task again.
  const status =
    view.status !== null && nodeStatusCount(node, view.status) !== 0 ? view.status : null;
  const requestedPage = view.status === status ? view.page : 0;
  const graphTotal = status === null ? node.total : nodeStatusCount(node, status);
  const page =
    graphTotal === null ? requestedPage : Math.min(requestedPage, lastPageOf(graphTotal));

  const { data, isError, isPlaceholderData, refetch } = useBrowseTaskResultList(
    {
      ...nodeTaskResultsParams(executionId, node),
      status: status ?? undefined,
      skip: page * NODE_TASK_PAGE_SIZE,
      limit: NODE_TASK_PAGE_SIZE,
    },
    // The previous page stays until the next one arrives.
    { refetchInterval: pollInterval, placeholderData: keepPreviousData },
  );
  const list = data?.data;
  const statusCounts = list?.status_counts ?? nodeStatusCounts(node);
  const statuses = orderedStatuses(statusCounts);
  if (status !== null && !statuses.includes(status)) statuses.push(status);

  return {
    list,
    isError,
    isPlaceholderData,
    refetch,
    /** The status and page on screen, which the graph may have narrowed from `view`. */
    status,
    page,
    lastPage: lastPageOf(graphTotal ?? list?.total ?? 0),
    statuses,
    statusCounts,
  };
}
