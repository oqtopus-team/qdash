import { useCallback } from "react";

import { useAnalysisSearch } from "./analysisSearch";
import { useTimeRangeSearch } from "./timeRangeSearch";
import type { SelectionMode } from "./types";

interface UseCorrelationUrlStateResult {
  /** The URL's chip, or `""` when it names none. */
  selectedChip: string;
  selectionMode: SelectionMode;
  xParameter: string;
  yParameter: string;
  startDate: string;
  endDate: string;
  setSelectedChip: (chip: string) => void;
  setSelectionMode: (mode: SelectionMode) => void;
  setXParameter: (parameter: string) => void;
  setYParameter: (parameter: string) => void;
  setStartDate: (date: string) => void;
  setEndDate: (date: string) => void;
  setQuickRange: (days: number) => void;
}

/** The correlation view of the Analysis page: chip, selection mode, both axes and time range. */
export function useCorrelationUrlState(): UseCorrelationUrlStateResult {
  const {
    search: { chip, mode, xParam, yParam, start, end },
    update,
  } = useAnalysisSearch();
  const range = useTimeRangeSearch({ start, end }, update);

  const setSelectedChip = useCallback(
    (next: string) => update({ chip: next || undefined }),
    [update],
  );
  const setSelectionMode = useCallback((next: SelectionMode) => update({ mode: next }), [update]);
  const setXParameter = useCallback((next: string) => update({ xParam: next }), [update]);
  const setYParameter = useCallback((next: string) => update({ yParam: next }), [update]);

  return {
    selectedChip: chip ?? "",
    selectionMode: mode,
    xParameter: xParam,
    yParameter: yParam,
    startDate: range.startDate,
    endDate: range.endDate,
    setSelectedChip,
    setSelectionMode,
    setXParameter,
    setYParameter,
    setStartDate: range.setStartDate,
    setEndDate: range.setEndDate,
    setQuickRange: range.setQuickRange,
  };
}
