import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import { timeRangeSearchShape, useTimeRangeSearch } from "./timeRangeSearch";
import { URL_DEFAULTS } from "./types";

/** The values the Chip page URL leaves out: the route strips them from every navigation. */
export const CHIP_SEARCH_DEFAULTS = {
  date: URL_DEFAULTS.DATE,
  task: URL_DEFAULTS.TASK,
  view: URL_DEFAULTS.VIEW,
} as const;

/**
 * The Chip page's URL: the chip, a legacy day (`date`), the task, a cooldown, the `start` and
 * `end` of the time range, and the grid view. Values are kept as written; a missing or repeated
 * one reads as its default.
 */
export const chipSearchSchema = z.object({
  chip: z.string().optional().catch(undefined),
  date: z.string().catch(CHIP_SEARCH_DEFAULTS.date),
  task: z.string().catch(CHIP_SEARCH_DEFAULTS.task),
  cooldown: z.string().optional().catch(undefined),
  view: z.string().catch(CHIP_SEARCH_DEFAULTS.view),
  ...timeRangeSearchShape,
});

type ChipSearch = z.output<typeof chipSearchSchema>;

interface UseChipUrlStateResult {
  /** The URL's chip, or `""` when it names none. */
  selectedChip: string;
  selectedDate: string;
  selectedTask: string;
  selectedCooldownId: string | null;
  startDate: string;
  endDate: string;
  hasTimeRangeParams: boolean;
  viewMode: string;
  setSelectedChip: (chip: string) => void;
  setSelectedDate: (date: string) => void;
  setSelectedTask: (task: string) => void;
  setSelectedCooldownId: (cooldownId: string | null) => void;
  setStartDate: (date: string) => void;
  setEndDate: (date: string) => void;
  setQuickRange: (days: number) => void;
  setViewMode: (mode: string) => void;
}

const chipRoute = getRouteApi("/_auth/chip/");

/**
 * Chip, task, time range and grid view of the Chip page, kept in the URL so reload and a shared
 * link restore them. Each change replaces the current history entry, as it did under `nuqs`.
 */
export function useChipUrlState(): UseChipUrlStateResult {
  const { chip, date, task, cooldown, start, end, view } = chipRoute.useSearch();
  const navigate = chipRoute.useNavigate();

  const update = useCallback(
    (changes: Partial<ChipSearch>) => {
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
  const setSelectedDate = useCallback((next: string) => update({ date: next }), [update]);
  const setSelectedTask = useCallback((next: string) => update({ task: next }), [update]);
  const setSelectedCooldownId = useCallback(
    (next: string | null) => update({ cooldown: next || undefined }),
    [update],
  );
  const setViewMode = useCallback((next: string) => update({ view: next }), [update]);

  return {
    selectedChip: chip ?? "",
    selectedDate: date,
    selectedTask: task,
    selectedCooldownId: cooldown ?? null,
    startDate: range.startDate,
    endDate: range.endDate,
    hasTimeRangeParams: range.hasRangeParams,
    viewMode: view,
    setSelectedChip,
    setSelectedDate,
    setSelectedTask,
    setSelectedCooldownId,
    setStartDate: range.setStartDate,
    setEndDate: range.setEndDate,
    setQuickRange: range.setQuickRange,
    setViewMode,
  };
}
