import { getGetChipDatesQueryOptions, getListChipsQueryOptions } from "@/client/chip/chip";
import {
  getGetExecutionActivityQueryOptions,
  getListExecutionGroupsQueryKey,
  getListExecutionGroupsQueryOptions,
  getListExecutionsQueryKey,
  getListExecutionsQueryOptions,
} from "@/client/execution/execution";
import { executionSearchSchema } from "@/hooks/url-state";
import type { PagePrefetchRequest } from "@/lib/router/prefetch";
import { DEFAULT_TIMEZONE } from "@/lib/utils/datetime";
import type { ChipResponse, GetExecutionActivityParams, ListExecutionsParams } from "@/schemas";

/*
 * The queries of the Executions list page, shared by the page and its route loader so the
 * prefetch asks for exactly the keys the page reads. This module stays free of components: the
 * route loader imports it into the route's entry chunk.
 */

export const EXECUTION_LIST_PAGE_SIZE = 20;

export const ACTIVITY_WINDOWS = [7, 30, 90] as const;
export type ActivityWindow = (typeof ACTIVITY_WINDOWS)[number];
export const DEFAULT_ACTIVITY_WINDOW: ActivityWindow = 30;

/** The project's chips, the most recently installed first; the first is the page's default. */
export function sortChipsByInstalledAt(chips: readonly ChipResponse[]): ChipResponse[] {
  return [...chips].sort((a, b) => {
    const dateA = a.installed_at ? new Date(a.installed_at).getTime() : 0;
    const dateB = b.installed_at ? new Date(b.installed_at).getTime() : 0;
    return dateB - dateA;
  });
}

/**
 * The list request for one chip, day and page. A picked day is filtered on the server, so every
 * run of that day is reachable, not only those on the first page; the day follows the UI's
 * display time zone.
 */
export function executionListParams(
  chipId: string,
  date: string,
  page: number,
): ListExecutionsParams {
  return {
    chip_id: chipId,
    skip: (page - 1) * EXECUTION_LIST_PAGE_SIZE,
    limit: EXECUTION_LIST_PAGE_SIZE,
    ...(date === "latest" ? {} : { date, timezone: DEFAULT_TIMEZONE }),
  };
}

/**
 * The flat and grouped list requests of one project. The key and header pin the project the page
 * shows, so a refetch during a project switch stays in its own project.
 */
export function executionListRequest(params: ListExecutionsParams, projectId: string | null) {
  return {
    flatQueryKey: [...getListExecutionsQueryKey(params), projectId],
    groupedQueryKey: [...getListExecutionGroupsQueryKey(params), projectId],
    request: projectId ? { headers: { "X-Project-Id": projectId } } : undefined,
  };
}

/**
 * The activity chart's request. Seven daily columns are too sparse to read, so the 7-day window
 * asks for 6-hour buckets: 28 columns, about as dense as the 30-day window.
 */
export function executionActivityParams(
  chipId: string,
  days: ActivityWindow,
): GetExecutionActivityParams & Required<Pick<GetExecutionActivityParams, "granularity">> {
  return {
    chip_id: chipId,
    days,
    timezone: DEFAULT_TIMEZONE,
    granularity: days === 7 ? "6h" : "day",
  };
}

/**
 * The first queries of the Executions page: the chip list, then, for the chip the page lists
 * (the URL's, or the latest installed when the URL names none), the list the URL selects, the
 * chip's days and its activity. Like the page, it asks about a chip only once the project's chip
 * list holds it, so a chip of another project is never requested.
 */
export async function prefetchExecutionListPage({
  queryClient,
  projectId,
  searchParams,
}: PagePrefetchRequest): Promise<unknown> {
  const search = executionSearchSchema.parse(Object.fromEntries(searchParams));
  const response = await queryClient.fetchQuery(getListChipsQueryOptions());
  const chips = sortChipsByInstalledAt(response.data.chips);
  const chipId = search.chip || chips[0]?.chip_id;
  if (!chipId || !chips.some((chip) => chip.chip_id === chipId)) return;

  const params = executionListParams(chipId, search.date, search.page);
  const list = executionListRequest(params, projectId);
  return Promise.all([
    search.flat
      ? queryClient.prefetchQuery(
          getListExecutionsQueryOptions(params, {
            query: { queryKey: list.flatQueryKey },
            request: list.request,
          }),
        )
      : queryClient.prefetchQuery(
          getListExecutionGroupsQueryOptions(params, {
            query: { queryKey: list.groupedQueryKey },
            request: list.request,
          }),
        ),
    queryClient.prefetchQuery(getGetChipDatesQueryOptions(chipId)),
    queryClient.prefetchQuery(
      getGetExecutionActivityQueryOptions(executionActivityParams(chipId, DEFAULT_ACTIVITY_WINDOW)),
    ),
  ]);
}
