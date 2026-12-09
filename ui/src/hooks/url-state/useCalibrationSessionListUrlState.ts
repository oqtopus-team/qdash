import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import { SESSION_ORIGIN_FILTERS, SESSION_STATUS_FILTERS } from "@/lib/executionArea";
import { searchFlag, searchPage } from "@/lib/router/searchSchema";

type SessionStatusFilter = (typeof SESSION_STATUS_FILTERS)[number];
type SessionOriginFilter = (typeof SESSION_ORIGIN_FILTERS)[number];

/** The values the calibration session list URL leaves out: the route strips them. */
export const SESSION_LIST_SEARCH_DEFAULTS = {
  status: "all",
  origin: "all",
  mine: false,
  page: 1,
} as const;

/**
 * The calibration session list's filters as a URL holds them: status, origin, only the user's
 * own sessions (`mine=true`), a chip, and the page. A missing or invalid value reads as its
 * default. A session page opened from the list carries the same fields to link back to it.
 */
export const sessionListSearchShape = {
  status: z.enum(SESSION_STATUS_FILTERS).catch(SESSION_LIST_SEARCH_DEFAULTS.status),
  origin: z.enum(SESSION_ORIGIN_FILTERS).catch(SESSION_LIST_SEARCH_DEFAULTS.origin),
  mine: searchFlag,
  chip: z.string().optional().catch(undefined),
  page: searchPage,
};

/** The calibration session list's URL. */
export const sessionListSearchSchema = z.object(sessionListSearchShape);

type SessionListSearch = z.output<typeof sessionListSearchSchema>;

interface UseCalibrationSessionListUrlStateResult {
  status: SessionStatusFilter;
  origin: SessionOriginFilter;
  mine: boolean;
  chip: string | null;
  /** One-based page, at least 1. A missing, non-numeric or non-positive `page` reads as 1. */
  page: number;
  setStatus: (status: SessionStatusFilter) => void;
  setOrigin: (origin: SessionOriginFilter) => void;
  setMine: (mine: boolean) => void;
  /** Filters by a chip, or shows every chip for `null`. */
  setChip: (chip: string | null) => void;
  setPage: (page: number) => void;
}

const sessionListRoute = getRouteApi("/_auth/calibration-sessions/");

/**
 * The calibration session list's filters and page, kept in the URL so reload and a link back
 * from a session page restore them. Each change replaces the current history entry, as it did
 * under `nuqs`, and changing a filter returns to the first page.
 */
export function useCalibrationSessionListUrlState(): UseCalibrationSessionListUrlStateResult {
  const { status, origin, mine, chip, page } = sessionListRoute.useSearch();
  const navigate = sessionListRoute.useNavigate();

  const update = useCallback(
    (changes: Partial<SessionListSearch>) => {
      void navigate({
        search: (prev) => ({ ...prev, ...changes }),
        replace: true,
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  const setStatus = useCallback(
    (next: SessionStatusFilter) => update({ status: next, page: 1 }),
    [update],
  );
  const setOrigin = useCallback(
    (next: SessionOriginFilter) => update({ origin: next, page: 1 }),
    [update],
  );
  const setMine = useCallback((next: boolean) => update({ mine: next, page: 1 }), [update]);
  const setChip = useCallback(
    (next: string | null) => update({ chip: next || undefined, page: 1 }),
    [update],
  );
  const setPage = useCallback(
    (next: number) => update({ page: next > 1 ? Math.floor(next) : 1 }),
    [update],
  );

  return {
    status,
    origin,
    mine,
    chip: chip ?? null,
    page,
    setStatus,
    setOrigin,
    setMine,
    setChip,
    setPage,
  };
}
