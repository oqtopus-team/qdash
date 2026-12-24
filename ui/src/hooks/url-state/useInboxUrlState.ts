import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import { searchPage } from "@/lib/router/searchSchema";

export const INBOX_FILTERS = ["all", "unread"] as const;
export type InboxFilter = (typeof INBOX_FILTERS)[number];

/** The values the Inbox URL leaves out: the route strips them from every navigation. */
export const INBOX_SEARCH_DEFAULTS = { filter: "all", page: 1 } as const;

/** `?filter=unread` and a one-based `page`; a missing or invalid value reads as its default. */
export const inboxSearchSchema = z.object({
  filter: z.enum(INBOX_FILTERS).catch(INBOX_SEARCH_DEFAULTS.filter),
  page: searchPage,
});

interface UseInboxUrlStateResult {
  /** `?filter=unread` shows unread items; a missing or unknown value shows everything. */
  filter: InboxFilter;
  /** One-based page, at least 1. A missing, non-numeric or non-positive `page` reads as 1. */
  page: number;
  /** Switches the filter and returns to the first page. */
  setFilter: (filter: InboxFilter) => void;
  /** Goes to a page; `replace` corrects the URL without adding a history entry. */
  setPage: (page: number, options?: { replace?: boolean }) => void;
}

const inboxRoute = getRouteApi("/_auth/inbox");

/**
 * Filter and page of the Inbox, kept in the URL so reload, Back and a shared link restore them.
 * Each change adds a history entry, and changing the filter returns to the first page.
 */
export function useInboxUrlState(): UseInboxUrlStateResult {
  const { filter, page } = inboxRoute.useSearch();
  const navigate = inboxRoute.useNavigate();

  const setFilter = useCallback(
    (next: InboxFilter) => {
      void navigate({
        search: (prev) => ({ ...prev, filter: next, page: 1 }),
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  const setPage = useCallback(
    (next: number, options: { replace?: boolean } = {}) => {
      void navigate({
        search: (prev) => ({ ...prev, page: next > 1 ? Math.floor(next) : 1 }),
        replace: options.replace,
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  return { filter, page, setFilter, setPage };
}
