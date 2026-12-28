import { useCallback, useMemo, useState } from "react";

import {
  couplingItems,
  couplingPairKey,
  pairsFromCouplingIds,
  placeCouplings,
  resolveChipCanvasSearch,
} from "@/components/canvas/chipCanvasCouplings";
import { ChipCanvasViewport, type ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import { CouplingDirectionToggle } from "@/components/canvas/CouplingDirectionToggle";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";
import { taskTileLabel } from "@/components/ui/TaskTileStatus";
import { useChipCanvasLayout } from "@/hooks/useChipCanvasLayout";
import { useCouplingTaskResults } from "@/hooks/useCouplingTaskResults";
import type { ChipTaskRow, ChipTaskRows } from "@/lib/utils/chipTaskRow";

import type { CouplingGridProps } from "./CouplingGrid";
import {
  COUPLING_TASK_HALF_HEIGHT,
  COUPLING_TASK_HALF_WIDTH,
  drawCouplingTaskFrame,
} from "@/components/canvas/couplingTaskCanvasDraw";
import { CouplingTaskInspector } from "./CouplingTaskInspector";
import { GridDownloadConfirmModal, GridDownloadControls } from "./GridDownloadControls";
import { GridLoadingPanel, GridTaskRequestAlerts } from "./GridTaskStatus";
import { CouplingTaskHistoryModal } from "./modals/CouplingTaskHistoryModal";
import { taskStatusColors } from "@/components/canvas/taskCanvasDraw";
import { useCanvasFigureCache } from "@/components/canvas/useCanvasFigureCache";
import { hasDownloadableArtifacts, useGridArtifactDownload } from "./useGridArtifactDownload";

const NO_QIDS: string[] = [];

/**
 * Canvas renderer of a chip's coupling task results, a drop-in alternative to `CouplingGrid`.
 * Like the grid it shows the couplings that have a result in the chosen direction, each as
 * its result figure once zoomed in enough to read it; selecting one shows its live result
 * figure in a side panel, and in download mode a click toggles its
 * download selection instead.
 */
export function CouplingTaskCanvas({
  chipId,
  topologyId,
  selectedTask,
  selectedDate,
  startAt,
  endAt,
  gridSize,
}: CouplingGridProps) {
  const [reversed, setReversed] = useState(false);
  const { data, isLoading, isFetching, isError, error } = useCouplingTaskResults({
    chipId,
    task: selectedTask,
    selectedDate,
    startAt,
    endAt,
  });
  const taskResultMap = useMemo<ChipTaskRows>(() => data?.data?.result ?? {}, [data?.data?.result]);
  const layout = useChipCanvasLayout(topologyId, gridSize, NO_QIDS);

  const couplings = useMemo(
    () =>
      placeCouplings(
        layout.topologyCouplings ?? pairsFromCouplingIds(Object.keys(taskResultMap)),
        reversed,
        layout.positionOf,
        (id) => taskResultMap[id] !== undefined,
      ),
    [layout, taskResultMap, reversed],
  );
  const items = useMemo(
    () => couplingItems(couplings, COUPLING_TASK_HALF_WIDTH, COUPLING_TASK_HALF_HEIGHT),
    [couplings],
  );
  const idByPair = useMemo(
    () => new Map(couplings.map((c) => [couplingPairKey(c.source, c.target), c.id])),
    [couplings],
  );
  const downloadableIds = useMemo(
    () => couplings.map((c) => c.id).filter((id) => hasDownloadableArtifacts(taskResultMap[id])),
    [couplings, taskResultMap],
  );
  const download = useGridArtifactDownload({
    tasksById: taskResultMap,
    downloadableIds,
    zipFilename: `${chipId}_${selectedTask}_${selectedDate}_coupling_artifacts.zip`,
  });

  // Kept by unordered pair, so the selection survives the direction toggle when both
  // directions have results.
  const [selectedPair, setSelectedPair] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const selectedId = selectedPair !== null ? (idByPair.get(selectedPair) ?? null) : null;

  const taskOf = useCallback(
    (id: string): ChipTaskRow | null => taskResultMap[id] ?? null,
    [taskResultMap],
  );
  const { isSelecting, selectedIds } = download;
  const figures = useCanvasFigureCache();
  const draw = useCallback(
    (frame: ChipCanvasFrame) =>
      drawCouplingTaskFrame(frame, {
        layout,
        couplings,
        taskOf,
        download: isSelecting
          ? {
              isSelected: (id) => selectedIds.has(id),
              isAvailable: (id) => hasDownloadableArtifacts(taskOf(id)),
            }
          : null,
        figures,
      }),
    [layout, couplings, taskOf, isSelecting, selectedIds, figures],
  );
  const getMinimapCellFill = useCallback(
    (row: number, col: number, colors: CanvasThemeColors) =>
      layout.qidAt[row * layout.cols + col] === undefined ? null : colors.base300,
    [layout],
  );
  const getMinimapItemFill = useCallback(
    (id: string, colors: CanvasThemeColors) => taskStatusColors(taskOf(id)?.status, colors).fill,
    [taskOf],
  );

  const selectCoupling = (id: string | null) => {
    const [a, b] = id !== null ? id.split("-").map(Number) : [];
    setSelectedPair(id !== null ? couplingPairKey(a, b) : null);
  };
  const activate = (id: string) => {
    if (!download.isSelecting) return false;
    if (hasDownloadableArtifacts(taskResultMap[id])) download.toggle(id);
    return true;
  };
  const describeCoupling = (id: string) => {
    const task = taskOf(id);
    const label = taskTileLabel("Coupling", id.replace("-", "→"), task?.status);
    if (!download.isSelecting) return label;
    if (!hasDownloadableArtifacts(task)) return `${label}, no figures to download`;
    return download.selectedIds.has(id) ? `${label}, selected for download` : label;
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

  return (
    <>
      <ChipCanvasViewport
        rows={layout.rows}
        cols={layout.cols}
        ariaLabel={`${selectedTask || "Task"} coupling canvas`}
        draw={draw}
        items={items}
        selectedId={selectedId}
        onSelectedIdChange={selectCoupling}
        onItemActivate={activate}
        getMinimapCellFill={getMinimapCellFill}
        getMinimapItemFill={getMinimapItemFill}
        renderTooltip={describeCoupling}
        describeItem={describeCoupling}
        onSearch={(query) =>
          resolveChipCanvasSearch(query, {
            muxGroups: layout.muxGroups,
            qubitCell: (qid) => layout.cellOf(qid),
            couplingItem: (a, b) => idByPair.get(couplingPairKey(a, b)) ?? null,
          })
        }
        searchLabel="Jump to coupling, qubit, or MUX"
        searchPlaceholder="0-1, Q12, or MUX 3"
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
        toolbarExtra={
          <>
            <CouplingDirectionToggle
              reversed={reversed}
              onToggle={() => {
                setReversed((r) => !r);
                download.cancel();
              }}
            />
            <GridDownloadControls download={download} />
          </>
        }
        aside={
          selectedId !== null && (
            <CouplingTaskInspector
              couplingId={selectedId}
              taskName={selectedTask}
              task={taskOf(selectedId)}
              onOpenHistory={() => setHistoryOpen(true)}
              onClose={() => setSelectedPair(null)}
            />
          )
        }
      />
      <GridDownloadConfirmModal download={download} />
      <CouplingTaskHistoryModal
        chipId={chipId}
        couplingId={selectedId ?? ""}
        taskName={selectedTask}
        isOpen={historyOpen && selectedId !== null}
        onClose={() => setHistoryOpen(false)}
        selectedDate={selectedDate}
      />
    </>
  );
}
