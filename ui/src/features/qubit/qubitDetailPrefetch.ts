import { getGetChipQueryOptions, getListChipsQueryOptions } from "@/client/chip/chip";
import { getListCooldownsQueryOptions } from "@/client/cooldown/cooldown";
import { prefetchDefaultBackendTasks, type PagePrefetchRequest } from "@/lib/router/prefetch";

/**
 * The first queries of a qubit detail page: the chip it names, the task catalog its cards list,
 * and the chip list and cool-downs of its selectors. Each task's results wait for the page, whose
 * default time range starts from the clock.
 */
export function prefetchQubitDetailPage(
  { queryClient }: PagePrefetchRequest,
  chipId: string,
): Promise<unknown> {
  return Promise.all([
    queryClient.prefetchQuery(getGetChipQueryOptions(chipId)),
    prefetchDefaultBackendTasks(queryClient),
    queryClient.prefetchQuery(getListChipsQueryOptions()),
    queryClient.prefetchQuery(
      getListCooldownsQueryOptions({ chip_id: chipId }, { query: { staleTime: 30_000 } }),
    ),
  ]);
}
