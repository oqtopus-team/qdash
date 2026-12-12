import { useCallback } from "react";

import { useAnalysisSearch } from "./analysisSearch";
import { useTimeRangeSearch } from "./timeRangeSearch";
import type { SelectionMode } from "./types";

interface UseHistogramUrlStateResult {
  /** The URL's chip, or `""` when it names none. */
  selectedChip: string;
  selectionMode: SelectionMode;
  selectedParameter: string;
  showAsErrorRate: boolean;
  customThreshold: number | null;
  startDate: string;
  endDate: string;
  setSelectedChip: (chip: string) => void;
  setSelectionMode: (mode: SelectionMode) => void;
  /** Selects a parameter and clears the custom threshold, which belonged to the previous one. */
  setSelectedParameter: (parameter: string) => void;
  setShowAsErrorRate: (show: boolean) => void;
  setCustomThreshold: (threshold: number | null) => void;
  setStartDate: (date: string) => void;
  setEndDate: (date: string) => void;
  setQuickRange: (days: number) => void;
}

/**
 * The histogram view of the Analysis page: chip, selection mode, parameter, error-rate flag,
 * custom threshold and time range.
 */
export function useHistogramUrlState(): UseHistogramUrlStateResult {
  const {
    search: { chip, mode, param, errorRate, threshold, start, end },
    update,
  } = useAnalysisSearch();
  const range = useTimeRangeSearch({ start, end }, update);

  const setSelectedChip = useCallback(
    (next: string) => update({ chip: next || undefined }),
    [update],
  );
  const setSelectionMode = useCallback((next: SelectionMode) => update({ mode: next }), [update]);
  const setSelectedParameter = useCallback(
    (next: string) => update({ param: next, threshold: undefined }),
    [update],
  );
  const setShowAsErrorRate = useCallback((next: boolean) => update({ errorRate: next }), [update]);
  const setCustomThreshold = useCallback(
    (next: number | null) => update({ threshold: next ?? undefined }),
    [update],
  );

  return {
    selectedChip: chip ?? "",
    selectionMode: mode,
    selectedParameter: param,
    showAsErrorRate: errorRate,
    customThreshold: threshold ?? null,
    startDate: range.startDate,
    endDate: range.endDate,
    setSelectedChip,
    setSelectionMode,
    setSelectedParameter,
    setShowAsErrorRate,
    setCustomThreshold,
    setStartDate: range.setStartDate,
    setEndDate: range.setEndDate,
    setQuickRange: range.setQuickRange,
  };
}
