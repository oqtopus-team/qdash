import { useCallback } from "react";

import { type QubitViewMode, useQubitDetailSearch } from "./qubitDetailSearch";
import { useTimeRangeSearch } from "./timeRangeSearch";

interface UseQubitDetailUrlStateResult {
  /** The URL's chip, or `""` when it names none. */
  selectedChip: string;
  selectedTask: string;
  qubitViewMode: QubitViewMode;
  startDate: string;
  endDate: string;
  setSelectedChip: (chip: string) => void;
  setSelectedTask: (task: string) => void;
  setQubitViewMode: (mode: QubitViewMode) => void;
  setStartDate: (date: string) => void;
  setEndDate: (date: string) => void;
  setQuickRange: (days: number) => void;
}

/** Chip, task, view and time range of the qubit detail page, kept in the URL. */
export function useQubitDetailUrlState(): UseQubitDetailUrlStateResult {
  const {
    search: { chip, task, qview, start, end },
    update,
  } = useQubitDetailSearch();
  const range = useTimeRangeSearch({ start, end }, update);

  const setSelectedChip = useCallback(
    (next: string) => update({ chip: next || undefined }),
    [update],
  );
  const setSelectedTask = useCallback((next: string) => update({ task: next }), [update]);
  const setQubitViewMode = useCallback((next: QubitViewMode) => update({ qview: next }), [update]);

  return {
    selectedChip: chip ?? "",
    selectedTask: task,
    qubitViewMode: qview,
    startDate: range.startDate,
    endDate: range.endDate,
    setSelectedChip,
    setSelectedTask,
    setQubitViewMode,
    setStartDate: range.setStartDate,
    setEndDate: range.setEndDate,
    setQuickRange: range.setQuickRange,
  };
}
