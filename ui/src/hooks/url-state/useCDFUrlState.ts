import { useCallback } from "react";

import { readParamList, useAnalysisSearch } from "./analysisSearch";
import { useTimeRangeSearch } from "./timeRangeSearch";
import { type SelectionMode, URL_DEFAULTS } from "./types";

interface UseCDFUrlStateResult {
  /** The URL's chip, or `""` when it names none. */
  selectedChip: string;
  selectionMode: SelectionMode;
  selectedParameters: string[];
  showAsErrorRate: boolean;
  startDate: string;
  endDate: string;
  setSelectedChip: (chip: string) => void;
  setSelectionMode: (mode: SelectionMode) => void;
  setSelectedParameters: (parameters: string[]) => void;
  setShowAsErrorRate: (show: boolean) => void;
  setStartDate: (date: string) => void;
  setEndDate: (date: string) => void;
  setQuickRange: (days: number) => void;
}

function isDefaultCdfParameters(parameters: string[]): boolean {
  const defaults = URL_DEFAULTS.CDF_PARAMETERS;
  return (
    parameters.length === defaults.length &&
    parameters.every((parameter, index) => parameter === defaults[index])
  );
}

/**
 * The CDF view of the Analysis page: chip, selection mode, parameters, error-rate flag and time
 * range. The default parameter list is left out of the URL.
 */
export function useCDFUrlState(): UseCDFUrlStateResult {
  const {
    search: { chip, mode, params, errorRate, start, end },
    update,
  } = useAnalysisSearch();
  const range = useTimeRangeSearch({ start, end }, update);

  const setSelectedChip = useCallback(
    (next: string) => update({ chip: next || undefined }),
    [update],
  );
  const setSelectionMode = useCallback((next: SelectionMode) => update({ mode: next }), [update]);
  const setSelectedParameters = useCallback(
    (next: string[]) =>
      update({ params: isDefaultCdfParameters(next) ? undefined : next.join(",") }),
    [update],
  );
  const setShowAsErrorRate = useCallback((next: boolean) => update({ errorRate: next }), [update]);

  return {
    selectedChip: chip ?? "",
    selectionMode: mode,
    selectedParameters: readParamList(params) ?? [...URL_DEFAULTS.CDF_PARAMETERS],
    showAsErrorRate: errorRate,
    startDate: range.startDate,
    endDate: range.endDate,
    setSelectedChip,
    setSelectionMode,
    setSelectedParameters,
    setShowAsErrorRate,
    setStartDate: range.setStartDate,
    setEndDate: range.setEndDate,
    setQuickRange: range.setQuickRange,
  };
}
