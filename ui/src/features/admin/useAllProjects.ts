import { useMemo } from "react";

import { useQuery } from "@tanstack/react-query";

import type { ProjectListItem } from "@/schemas";

import { getListAllProjectsQueryKey, listAllProjects } from "@/client/admin/admin";

const PAGE_SIZE = 100;

/** The projects after the first `loaded` ones, page by page until the API has no more. */
async function fetchRemaining(loaded: number, signal: AbortSignal): Promise<ProjectListItem[]> {
  const remaining: ProjectListItem[] = [];
  for (;;) {
    const skip = loaded + remaining.length;
    const { data } = await listAllProjects({ skip, limit: PAGE_SIZE }, undefined, signal);
    remaining.push(...data.projects);
    if (data.projects.length === 0 || skip + data.projects.length >= data.total) return remaining;
  }
}

/**
 * Every project, given the first page of them and their number. It requests the other pages only
 * when there are some.
 */
export function useAllProjects(firstPage: ProjectListItem[], total: number) {
  const hasMore = total > firstPage.length;
  const { data, isError, isFetching, refetch } = useQuery({
    // Below the list's own key, so a change that invalidates the list reaches this query too.
    queryKey: [...getListAllProjectsQueryKey(), "remaining", firstPage.length],
    queryFn: ({ signal }) => fetchRemaining(firstPage.length, signal),
    enabled: hasMore,
  });
  const projects = useMemo(() => {
    // A project deleted between two requests moves the others, which can repeat one.
    const all = [...firstPage, ...((hasMore && data) || [])];
    return [...new Map(all.map((item) => [item.project_id, item])).values()];
  }, [firstPage, data, hasMore]);
  // The cache outlives the other pages: without `hasMore` its projects and its error are obsolete.
  return { projects, isError: hasMore && isError, isFetching, refetch };
}
