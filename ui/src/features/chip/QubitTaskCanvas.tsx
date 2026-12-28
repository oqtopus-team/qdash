import { useCallback, useMemo, useState } from "react";

import { resolveChipCanvasSearch } from "@/components/canvas/chipCanvasCouplings";
import type { ChipCanvasItem } from "@/components/canvas/chipCanvasMath";
import { ChipCanvasViewport, type ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";
import { useChipCanvasLayout } from "@/hooks/useChipCanvasLayout";
import { useQubitTaskResults } from "@/hooks/useQubitTaskResults";
import { taskTileLabel } from "@/components/ui/TaskTileStatus";
import type { ChipTaskRow, ChipTaskRows } from "@/lib/utils/chipTaskRow";

import { GridDownloadConfirmModal, GridDownloadControls } from "./GridDownloadControls";
import { GridLoadingPanel, GridTaskRequestAlerts } from "./GridTaskStatus";
import { TaskHistoryModal } from "./modals/TaskHistoryModal";
import type { QubitGridProps } from "./QubitGrid";
import { drawQubitTaskFrame } from "@/components/canvas/qubitTaskCanvasDraw";
import { QubitTaskInspector } from "./QubitTaskInspector";
import { taskStatusColors } from "@/components/canvas/taskCanvasDraw";
import { useCanvasFigureCache } from "@/components/canvas/useCanvasFigureCache";
import { hasDownloadableArtifacts, useGridArtifactDownload } from "./useGridArtifactDownload";

const numericId = (qid: string) => parseInt(qid.replace(/\D/g, ""), 10);

/**
 * Canvas renderer of a chip's per-qubit task results, a drop-in alternative to `QubitGrid`.
 * Each qubit shows its result figure once zoomed in enough to read it. Selecting a qubit
 * (click or arrow keys) shows its live result figure in a side panel; in download mode a
 * click toggles the qubit's download selection instead.
 */
export function QubitTaskCanvas({
  chipId,
  topologyId,
  selectedTask,
  selectedDate,
  startAt,
  endAt,
  gridSize,
}: QubitGridProps) {
  const {
    data: taskResponse,
    isLoading,
    isFetching,
    isError,
    error,
  } = useQubitTaskResults({ chipId, task: selectedTask, selectedDate, startAt, endAt });
  const taskResultMap = useMemo<ChipTaskRows>(
    () => taskResponse?.data?.result ?? {},
    [taskResponse?.data?.result],
  );
  const dataQids = useMemo(() => Object.keys(taskResultMap), [taskResultMap]);
  const downloadableQids = useMemo(
    () => dataQids.filter((qid) => hasDownloadableArtifacts(taskResultMap[qid])),
    [dataQids, taskResultMap],
  );
  const download = useGridArtifactDownload({
    tasksById: taskResultMap,
    downloadableIds: downloadableQids,
    zipFilename: `${chipId}_${selectedTask}_${selectedDate}_artifacts.zip`,
  });
  const layout = useChipCanvasLayout(topologyId, gridSize, dataQids);

  // Result key of each qubit by numeric ID, so "Q05" results match the topology's "5".
  const resultKeyByNumber = useMemo(
    () => new Map(dataQids.map((key) => [numericId(key), key])),
    [dataQids],
  );
  const resultKeyOf = useCallback(
    (qid: string) => resultKeyByNumber.get(numericId(qid)) ?? null,
    [resultKeyByNumber],
  );
  const taskOf = useCallback(
    (qid: string): ChipTaskRow | null => {
      const key = resultKeyOf(qid);
      return key !== null ? (taskResultMap[key] ?? null) : null;
    },
    [resultKeyOf, taskResultMap],
  );

  const items = useMemo(() => {
    const placed: ChipCanvasItem[] = [];
    const seen = new Set<string>();
    layout.qidAt.forEach((qid, index) => {
      if (qid === undefined || seen.has(qid)) return;
      seen.add(qid);
      placed.push({
        id: qid,
        row: Math.floor(index / layout.cols),
        col: index % layout.cols,
        halfWidth: 0.5,
        halfHeight: 0.5,
      });
    });
    return placed;
  }, [layout]);

  const [selectedQid, setSelectedQid] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const selected = selectedQid !== null && items.some((item) => item.id === selectedQid);
  const activeQid = selected ? selectedQid : null;

  const { isSelecting, selectedIds } = download;
  const figures = useCanvasFigureCache();
  const draw = useCallback(
    (frame: ChipCanvasFrame) =>
      drawQubitTaskFrame(frame, {
        layout,
        taskOf,
        download: isSelecting
          ? {
              isSelected: (qid) => {
                const key = resultKeyOf(qid);
                return key !== null && selectedIds.has(key);
              },
              isAvailable: (qid) => hasDownloadableArtifacts(taskOf(qid)),
            }
          : null,
        figures,
      }),
    [layout, taskOf, resultKeyOf, isSelecting, selectedIds, figures],
  );
  const getMinimapCellFill = useCallback(
    (row: number, col: number, colors: CanvasThemeColors) => {
      const qid = layout.qidAt[row * layout.cols + col];
      if (qid === undefined) return null;
      const task = taskOf(qid);
      return task ? taskStatusColors(task.status, colors).fill : colors.base300;
    },
    [layout, taskOf],
  );

  const activate = (qid: string) => {
    if (!download.isSelecting) return false;
    const key = resultKeyOf(qid);
    if (key !== null && hasDownloadableArtifacts(taskResultMap[key])) download.toggle(key);
    return true;
  };
  const describeQubit = (qid: string) => {
    const task = taskOf(qid);
    if (!task) return `Qubit ${qid}: no result`;
    const key = resultKeyOf(qid);
    const label = taskTileLabel("Qubit", qid, task.status);
    if (!download.isSelecting) return label;
    if (!hasDownloadableArtifacts(task)) return `${label}, no figures to download`;
    return key !== null && download.selectedIds.has(key)
      ? `${label}, selected for download`
      : label;
  };

  if (isLoading) {
    return (
      <GridLoadingPanel
        className="flex flex-col w-full mt-4"
        isFullscreen={false}
        onExitFullscreen={() => undefined}
      />
    );
  }

  const historyQid = activeQid !== null ? (resultKeyOf(activeQid) ?? activeQid) : "";

  return (
    <>
      <ChipCanvasViewport
        rows={layout.rows}
        cols={layout.cols}
        ariaLabel={`${selectedTask || "Task"} qubit canvas`}
        draw={draw}
        items={items}
        selectedId={activeQid}
        onSelectedIdChange={setSelectedQid}
        onItemActivate={activate}
        getMinimapCellFill={getMinimapCellFill}
        renderTooltip={describeQubit}
        describeItem={describeQubit}
        onSearch={(query) =>
          resolveChipCanvasSearch(query, {
            muxGroups: layout.muxGroups,
            qubitItem: (qid) => items.find((item) => numericId(item.id) === qid)?.id ?? null,
            qubitCell: () => null,
          })
        }
        searchLabel="Jump to qubit or MUX"
        searchPlaceholder="Q12 or MUX 3"
        banner={
          <GridTaskRequestAlerts
            selectedTask={selectedTask}
            selectedDate={selectedDate}
            startAt={startAt}
            endAt={endAt}
            isRefreshing={isFetching && !isLoading}
            isError={isError}
            error={error}
          />
        }
        toolbarExtra={<GridDownloadControls download={download} />}
        aside={
          activeQid !== null && (
            <QubitTaskInspector
              chipId={chipId}
              qid={activeQid}
              taskName={selectedTask}
              task={taskOf(activeQid)}
              onOpenHistory={() => setHistoryOpen(true)}
              onClose={() => setSelectedQid(null)}
            />
          )
        }
      />
      <GridDownloadConfirmModal download={download} />
      <TaskHistoryModal
        chipId={chipId}
        qid={historyQid}
        taskName={selectedTask}
        isOpen={historyOpen && activeQid !== null}
        onClose={() => setHistoryOpen(false)}
        selectedDate={selectedDate}
      />
    </>
  );
}
