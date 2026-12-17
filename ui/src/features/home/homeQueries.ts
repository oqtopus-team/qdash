import { getListChipsQueryOptions } from "@/client/chip/chip";
import {
  getGetExecutionActivityQueryKey,
  getGetExecutionActivityQueryOptions,
} from "@/client/execution/execution";
import { getListAllFlowSchedulesQueryOptions } from "@/client/flow/flow";
import { getListTaskResultsQueryOptions } from "@/client/task-result/task-result";
import type { PagePrefetchRequest } from "@/lib/router/prefetch";
import { DEFAULT_TIMEZONE } from "@/lib/utils/datetime";
import type { GetExecutionActivityParams, ListTaskResultsParams } from "@/schemas";

/** Home shows a fixed month; the Execution page offers other windows. */
export const HOME_ACTIVITY_DAYS = 30;

/** How long each Home section reuses its data before a remount or refocus refetches it. */
export const HOME_STALE_TIME_MS = {
  chips: 30_000,
  failedResults: 15_000,
  schedules: 30_000,
  activity: 30_000,
} as const;

/** The latest failed task results Home lists under "Needs attention". */
export const HOME_FAILED_RESULTS_PARAMS: ListTaskResultsParams = { status: "failed", limit: 5 };

const HOME_ACTIVITY_PARAMS: GetExecutionActivityParams = {
  days: HOME_ACTIVITY_DAYS,
  timezone: DEFAULT_TIMEZONE,
};

/**
 * The execution activity request of one project. It has no chip, so only the project header tells
 * projects apart: the cache is keyed by project and the header is pinned to that key's project.
 * Switching projects invalidates every query before the section unmounts, and that refetch must
 * not store the new project's counts under the old project's key.
 */
export function homeActivityRequest(projectId: string | null) {
  return {
    params: HOME_ACTIVITY_PARAMS,
    queryKey: [...getGetExecutionActivityQueryKey(HOME_ACTIVITY_PARAMS), projectId],
    request: projectId ? { headers: { "X-Project-Id": projectId } } : undefined,
  };
}

/** The first queries of the Home page, with the same keys and stale times as its sections. */
export function prefetchHomePage({
  queryClient,
  projectId,
}: PagePrefetchRequest): Promise<unknown> {
  const activity = homeActivityRequest(projectId);
  return Promise.all([
    queryClient.prefetchQuery(
      getListChipsQueryOptions({ query: { staleTime: HOME_STALE_TIME_MS.chips } }),
    ),
    queryClient.prefetchQuery(
      getListTaskResultsQueryOptions(HOME_FAILED_RESULTS_PARAMS, {
        query: { staleTime: HOME_STALE_TIME_MS.failedResults },
      }),
    ),
    queryClient.prefetchQuery(
      getListAllFlowSchedulesQueryOptions(undefined, {
        query: { staleTime: HOME_STALE_TIME_MS.schedules },
      }),
    ),
    queryClient.prefetchQuery(
      getGetExecutionActivityQueryOptions(activity.params, {
        query: { queryKey: activity.queryKey, staleTime: HOME_STALE_TIME_MS.activity },
        request: activity.request,
      }),
    ),
  ]);
}
