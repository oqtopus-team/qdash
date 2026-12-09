import { useCallback } from "react";

import { parseAsString, parseAsStringLiteral, useQueryState } from "nuqs";

import { SELECTION_MODES, type SelectionMode } from "./types";

interface UseOverviewUrlStateResult {
  selectedChip: string;
  selectionMode: SelectionMode;
  setSelectedChip: (chip: string) => void;
  setSelectionMode: (mode: SelectionMode) => void;
}

/**
 * Chip and selection mode of the Overview page, in the `chip` and `mode` URL params the Metrics
 * page also uses; an unknown mode reads as `latest`, as on the Metrics page. It stays on `nuqs` until its route moves to `validateSearch` together with
 * `useRangeModeUrlState`, which the page also reads.
 */
export function useOverviewUrlState(): UseOverviewUrlStateResult {
  const [selectedChip, setSelectedChipState] = useQueryState("chip", parseAsString);
  const [selectionMode, setSelectionModeState] = useQueryState(
    "mode",
    parseAsStringLiteral(SELECTION_MODES),
  );

  const setSelectedChip = useCallback(
    (chip: string) => {
      void setSelectedChipState(chip || null);
    },
    [setSelectedChipState],
  );

  const setSelectionMode = useCallback(
    (mode: SelectionMode) => {
      void setSelectionModeState(mode === "latest" ? null : mode);
    },
    [setSelectionModeState],
  );

  return {
    selectedChip: selectedChip ?? "",
    selectionMode: selectionMode ?? "latest",
    setSelectedChip,
    setSelectionMode,
  };
}
