import { useCallback } from "react";

import { useQubitDetailSearch } from "./qubitDetailSearch";

interface UseQubitTimeSeriesUrlStateResult {
  selectedParameter: string;
  selectedTag: string;
  setSelectedParameter: (parameter: string) => void;
  setSelectedTag: (tag: string) => void;
}

/** The parameter and tag of the qubit detail page's time-series view, kept in the URL. */
export function useQubitTimeSeriesUrlState(): UseQubitTimeSeriesUrlStateResult {
  const {
    search: { param, tag },
    update,
  } = useQubitDetailSearch();

  const setSelectedParameter = useCallback((next: string) => update({ param: next }), [update]);
  const setSelectedTag = useCallback((next: string) => update({ tag: next }), [update]);

  return { selectedParameter: param, selectedTag: tag, setSelectedParameter, setSelectedTag };
}
