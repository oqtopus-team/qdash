import { useCallback } from "react";

import { type AnalysisView, readParamList, useAnalysisSearch } from "./analysisSearch";

interface UseAnalysisUrlStateResult {
  /** The URL's chip, or `""` when it names none. */
  selectedChip: string;
  selectedParameter: string;
  /** The time series' secondary-axis parameters. */
  selectedParameters: string[];
  /** The URL's tag, or `""` when it names none. */
  selectedTag: string;
  analysisViewType: AnalysisView;
  setSelectedChip: (chip: string) => void;
  setSelectedParameter: (parameter: string) => void;
  setSelectedParameters: (parameters: string[]) => void;
  setSelectedTag: (tag: string) => void;
  setAnalysisViewType: (type: AnalysisView) => void;
}

/**
 * The Analysis page's view and the time series' chip, parameters and tag. The view and the
 * parameter stay in the URL even at their defaults, as they did under `nuqs`.
 */
export function useAnalysisUrlState(): UseAnalysisUrlStateResult {
  const {
    search: { aview, chip, parameter, params, tag },
    update,
  } = useAnalysisSearch();

  const setSelectedChip = useCallback(
    (next: string) => update({ chip: next || undefined }),
    [update],
  );
  const setSelectedParameter = useCallback((next: string) => update({ parameter: next }), [update]);
  const setSelectedParameters = useCallback(
    (next: string[]) => update({ params: next.length > 0 ? next.join(",") : undefined }),
    [update],
  );
  const setSelectedTag = useCallback(
    (next: string) => update({ tag: next || undefined }),
    [update],
  );
  const setAnalysisViewType = useCallback(
    (next: AnalysisView) => update({ aview: next }),
    [update],
  );

  return {
    selectedChip: chip ?? "",
    selectedParameter: parameter ?? "t1",
    selectedParameters: readParamList(params) ?? [],
    selectedTag: tag ?? "",
    analysisViewType: aview ?? "timeseries",
    setSelectedChip,
    setSelectedParameter,
    setSelectedParameters,
    setSelectedTag,
    setAnalysisViewType,
  };
}
