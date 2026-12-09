import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import { dateTimeLocalToDate } from "@/lib/utils/datetime";

import { timeRangeSearchShape, useTimeRangeSearch } from "./timeRangeSearch";
import { SELECTION_MODES, type SelectionMode } from "./types";

/** The values the Overview page URL leaves out: the route strips them from every navigation. */
export const OVERVIEW_SEARCH_DEFAULTS = { mode: "latest" } as const;

/**
 * The Overview page's URL: the chip, how each entity's value is picked (`mode`), and the `start`
 * and `end` of the time range, in the params the Metrics page also uses. A missing, repeated or
 * unknown `mode` reads as `latest`.
 */
export const overviewSearchSchema = z.object({
  chip: z.string().optional().catch(undefined),
  mode: z.enum(SELECTION_MODES).catch(OVERVIEW_SEARCH_DEFAULTS.mode),
  ...timeRangeSearchShape,
});

type OverviewSearch = z.output<typeof overviewSearchSchema>;

interface UseOverviewUrlStateResult {
  /** The URL's chip, or `""` when it names none. */
  selectedChip: string;
  selectionMode: SelectionMode;
  startDate: string;
  endDate: string;
  /** Both `start` and `end` are in the URL as valid datetime-local values. */
  hasUrlRange: boolean;
  setSelectedChip: (chip: string) => void;
  setSelectionMode: (mode: SelectionMode) => void;
  setStartDate: (date: string) => void;
  setEndDate: (date: string) => void;
  setQuickRange: (days: number) => void;
}

const overviewRoute = getRouteApi("/_auth/overview");

/**
 * Chip, selection mode and time range of the Overview page, kept in the URL so reload and a
 * shared link restore them. Each change replaces the current history entry, as it did under
 * `nuqs`.
 */
export function useOverviewUrlState(): UseOverviewUrlStateResult {
  const { chip, mode, start, end } = overviewRoute.useSearch();
  const navigate = overviewRoute.useNavigate();

  const update = useCallback(
    (changes: Partial<OverviewSearch>) => {
      void navigate({
        search: (prev) => ({ ...prev, ...changes }),
        replace: true,
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  const range = useTimeRangeSearch({ start, end }, update);

  const setSelectedChip = useCallback(
    (next: string) => update({ chip: next || undefined }),
    [update],
  );
  const setSelectionMode = useCallback((next: SelectionMode) => update({ mode: next }), [update]);

  return {
    selectedChip: chip ?? "",
    selectionMode: mode,
    startDate: range.startDate,
    endDate: range.endDate,
    hasUrlRange:
      start !== undefined &&
      end !== undefined &&
      dateTimeLocalToDate(start) !== null &&
      dateTimeLocalToDate(end) !== null,
    setSelectedChip,
    setSelectionMode,
    setStartDate: range.setStartDate,
    setEndDate: range.setEndDate,
    setQuickRange: range.setQuickRange,
  };
}
