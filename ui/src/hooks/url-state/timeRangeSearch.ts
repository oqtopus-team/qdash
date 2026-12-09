import { useCallback, useMemo } from "react";

import { z } from "zod";

import { dateToDateTimeLocal } from "@/lib/utils/datetime";

const DAY_MS = 24 * 60 * 60 * 1000;

/** The last `days` days up to now, as `datetime-local` values for `start` and `end`. */
export function lastDaysRange(days: number): { start: string; end: string } {
  const now = new Date();
  return {
    start: dateToDateTimeLocal(new Date(now.getTime() - days * DAY_MS)),
    end: dateToDateTimeLocal(now),
  };
}

/**
 * The `start` and `end` fields of a route's search schema. Either may be absent; a present value
 * is kept as written, even when it is not a valid `datetime-local` value, as `nuqs` kept it.
 */
export const timeRangeSearchShape = {
  start: z.string().optional().catch(undefined),
  end: z.string().optional().catch(undefined),
};

interface TimeRangeSearch {
  start?: string;
  end?: string;
}

interface TimeRangeSearchState {
  /** The URL's `start`, or seven days before the page opened. */
  startDate: string;
  /** The URL's `end`, or the time the page opened. */
  endDate: string;
  /** Either URL param is set, even if it is not a valid datetime-local value. */
  hasRangeParams: boolean;
  setStartDate: (date: string) => void;
  setEndDate: (date: string) => void;
  /** Sets the range to the last `days` days up to now. */
  setQuickRange: (days: number) => void;
}

/**
 * The time range of a page whose route reads `start` and `end` through `timeRangeSearchShape`.
 * `update` writes the changed fields to the route's search; an empty date removes its param.
 */
export function useTimeRangeSearch(
  { start, end }: TimeRangeSearch,
  update: (changes: TimeRangeSearch) => void,
): TimeRangeSearchState {
  // The default range is fixed when the page opens, so it does not move on each render.
  const defaults = useMemo(() => lastDaysRange(7), []);

  const setStartDate = useCallback(
    (date: string) => update({ start: date || undefined }),
    [update],
  );
  const setEndDate = useCallback((date: string) => update({ end: date || undefined }), [update]);
  const setQuickRange = useCallback((days: number) => update(lastDaysRange(days)), [update]);

  return {
    startDate: start ?? defaults.start,
    endDate: end ?? defaults.end,
    hasRangeParams: Boolean(start || end),
    setStartDate,
    setEndDate,
    setQuickRange,
  };
}
