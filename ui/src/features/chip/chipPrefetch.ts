import { getGetChipQueryOptions, getListChipsQueryOptions } from "@/client/chip/chip";
import { prefetchDefaultBackendTasks, type PagePrefetchRequest } from "@/lib/router/prefetch";

/**
 * The first queries of the Chip page: the chip list, the task catalog, and the chip the URL names.
 * Like the page, it asks for that chip only once the project's chip list holds it, so a chip of
 * another project is never requested.
 */
export function prefetchChipPage({
  queryClient,
  searchParams,
}: PagePrefetchRequest): Promise<unknown> {
  const chipId = searchParams.get("chip");
  return Promise.all([
    prefetchDefaultBackendTasks(queryClient),
    queryClient.fetchQuery(getListChipsQueryOptions()).then((response) => {
      if (!chipId || !response.data.chips.some((chip) => chip.chip_id === chipId)) return;
      return queryClient.prefetchQuery(getGetChipQueryOptions(chipId));
    }),
  ]);
}
