import { useCallback, useEffect, useState } from "react";

import { parseAsString, useQueryState } from "nuqs";

import { URL_DEFAULTS } from "./types";

interface UseQubitDetailUrlStateResult {
  selectedChip: string;
  selectedTask: string;
  qubitViewMode: string;
  setSelectedChip: (chip: string) => void;
  setSelectedTask: (task: string) => void;
  setQubitViewMode: (mode: string) => void;
  isInitialized: boolean;
}

/**
 * Chip, task and view of the qubit detail page, in the `chip`, `task` and `qview` URL params.
 * It stays on `nuqs` until its route moves to `validateSearch` together with
 * `useQubitTimeSeriesUrlState` and `useRangeModeUrlState`, which the page also reads.
 */
export function useQubitDetailUrlState(): UseQubitDetailUrlStateResult {
  const [isInitialized, setIsInitialized] = useState(false);
  const [selectedChip, setSelectedChipState] = useQueryState("chip", parseAsString);
  const [selectedTask, setSelectedTaskState] = useQueryState("task", parseAsString);
  const [qubitViewMode, setQubitViewModeState] = useQueryState("qview", parseAsString);

  useEffect(() => {
    setIsInitialized(true);
  }, []);

  const setSelectedChip = useCallback(
    (chip: string) => {
      void setSelectedChipState(chip || null);
    },
    [setSelectedChipState],
  );

  const setSelectedTask = useCallback(
    (task: string) => {
      void setSelectedTaskState(task === URL_DEFAULTS.TASK ? null : task);
    },
    [setSelectedTaskState],
  );

  const setQubitViewMode = useCallback(
    (mode: string) => {
      void setQubitViewModeState(mode === "dashboard" ? null : mode);
    },
    [setQubitViewModeState],
  );

  return {
    selectedChip: selectedChip ?? "",
    selectedTask: selectedTask ?? URL_DEFAULTS.TASK,
    qubitViewMode: qubitViewMode ?? "dashboard",
    setSelectedChip,
    setSelectedTask,
    setQubitViewMode,
    isInitialized,
  };
}
