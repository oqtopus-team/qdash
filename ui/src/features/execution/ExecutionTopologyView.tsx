import { useCallback, useMemo, useState } from "react";

import type { Task } from "@/schemas";

import { useGetChip } from "@/client/chip/chip";
import {
  couplingItems,
  couplingPairKey,
  pairsFromCouplingIds,
  placeCouplings,
  resolveChipCanvasSearch,
  type CanvasCoupling,
} from "@/components/canvas/chipCanvasCouplings";
import type { ChipCanvasItem } from "@/components/canvas/chipCanvasMath";
import { ChipCanvasViewport, type ChipCanvasFrame } from "@/components/canvas/ChipCanvasViewport";
import {
  COUPLING_TASK_HALF_HEIGHT,
  COUPLING_TASK_HALF_WIDTH,
  drawCouplingTaskFrame,
} from "@/components/canvas/couplingTaskCanvasDraw";
import { drawQubitTaskFrame } from "@/components/canvas/qubitTaskCanvasDraw";
import { taskStatusColors } from "@/components/canvas/taskCanvasDraw";
import { useCanvasFigureCache } from "@/components/canvas/useCanvasFigureCache";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";
import { taskTileLabel } from "@/components/ui/TaskTileStatus";
import { taskWarningsLabel } from "@/components/ui/TaskWarnings";
import { ExecutionTaskDetailModal } from "@/features/execution/ExecutionTaskDetailModal";
import { ExecutionTaskInspector } from "@/features/execution/ExecutionTaskInspector";
import {
  type TopologyMode,
  buildTaskOccurrences,
  filterTaskGroupsByOccurrence,
  groupTasksByEntity,
  resolveInitialTaskIndex,
} from "@/features/execution/executionTopologyTasks";
import { useChipCanvasLayout } from "@/hooks/useChipCanvasLayout";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";

interface ExecutionTopologyViewProps {
  chipId: string;
  executionId: string;
  executionName?: string;
  /** The execution's status; a task result is diagnosed only once the execution ended. */
  executionStatus?: string | null;
  tasks: Task[];
  topologyMode: TopologyMode;
  /** Key of the workflow task occurrence to draw, from `buildTaskOccurrences`. */
  occurrenceKey: string;
}

const NO_QIDS: string[] = [];
const NO_TASKS: Task[] = [];

// Aggregate status: worst status wins
function aggregateStatus(tasks: Task[]): string {
  if (tasks.some((t) => t.status === "failed")) return "failed";
  if (tasks.some((t) => t.status === "running")) return "running";
  if (tasks.every((t) => t.status === "completed")) return "completed";
  return "pending";
}

/** An entity keeps its status color; quality warnings show up in its tooltip and accessible name. */
function withWarningCount(label: string, tasks: Task[]): string {
  const count = tasks.reduce((total, task) => total + (task.warnings?.length ?? 0), 0);
  return count > 0 ? `${label} · ${taskWarningsLabel(count)}` : label;
}

const unorderedCouplingLabel = (coupling: CanvasCoupling) => coupling.id;

/**
 * Chip topology canvas for one execution. Each qubit or coupling that ran the selected
 * occurrence shows its result; selecting one opens a side inspector, and from there (or with
 * Enter) a detail modal listing every task it ran in the execution.
 */
export function ExecutionTopologyView({
  chipId,
  executionId,
  executionName,
  executionStatus,
  tasks,
  topologyMode,
  occurrenceKey,
}: ExecutionTopologyViewProps) {
  const isCouplingMode = topologyMode === "2q";
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);
  const viewKey = `${executionId}:${topologyMode}:${occurrenceKey}`;
  const [selectionViewKey, setSelectionViewKey] = useState(viewKey);
  const select = (id: string | null) => {
    setSelectedId(id);
    setDetailOpen(false);
  };

  const { data: chipData } = useGetChip(chipId, {
    query: { staleTime: Infinity, gcTime: Infinity, enabled: !!chipId },
  });
  const chipSize = chipData?.data?.size ?? 64;
  const topologyId = chipData?.data?.topology_id ?? `square-lattice-mux-${chipSize}`;
  const layout = useChipCanvasLayout(topologyId, Math.ceil(Math.sqrt(chipSize)), NO_QIDS);

  const allTasksByEntity = useMemo(() => {
    const { oneQubit, coupling } = groupTasksByEntity(tasks);
    return isCouplingMode ? coupling : oneQubit;
  }, [tasks, isCouplingMode]);
  const { keyByTask } = useMemo(
    () => buildTaskOccurrences(tasks, topologyMode),
    [tasks, topologyMode],
  );
  const tasksByEntity = useMemo(
    () => filterTaskGroupsByOccurrence(allTasksByEntity, keyByTask, occurrenceKey),
    [allTasksByEntity, keyByTask, occurrenceKey],
  );
  // The first run supplies the figure; the status covers every run of the occurrence.
  const rowById = useMemo(
    () =>
      new Map<string, ChipTaskRow>(
        Object.entries(tasksByEntity).map(([id, runs]) => [
          id,
          { ...runs[0], status: runs.length === 1 ? runs[0].status : aggregateStatus(runs) },
        ]),
      ),
    [tasksByEntity],
  );

  const couplings = useMemo(
    () =>
      isCouplingMode
        ? placeCouplings(pairsFromCouplingIds(rowById.keys()), false, layout.cellOf)
        : [],
    [isCouplingMode, rowById, layout],
  );
  const items = useMemo((): ChipCanvasItem[] => {
    if (isCouplingMode) {
      return couplingItems(couplings, COUPLING_TASK_HALF_WIDTH, COUPLING_TASK_HALF_HEIGHT);
    }
    return layout.qidAt.flatMap((qid, index) =>
      qid !== undefined && rowById.has(qid)
        ? {
            id: qid,
            row: Math.floor(index / layout.cols),
            col: index % layout.cols,
            halfWidth: 0.5,
            halfHeight: 0.5,
          }
        : [],
    );
  }, [isCouplingMode, couplings, layout, rowById]);
  const itemIds = useMemo(() => new Set(items.map((item) => item.id)), [items]);

  // A selection belongs to the view it was made in and ends when its entity leaves the canvas.
  // It is cleared, not just hidden, so it cannot reopen by itself when the entity comes back.
  if (selectionViewKey !== viewKey || (selectedId !== null && !itemIds.has(selectedId))) {
    setSelectionViewKey(viewKey);
    select(null);
  }

  const figures = useCanvasFigureCache();
  const draw = useCallback(
    (frame: ChipCanvasFrame) => {
      const state = {
        layout,
        taskOf: (id: string) => rowById.get(id) ?? null,
        countOf: (id: string) => tasksByEntity[id]?.length ?? 0,
        figures,
      };
      if (isCouplingMode) {
        drawCouplingTaskFrame(frame, { ...state, couplings, labelOf: unorderedCouplingLabel });
      } else {
        drawQubitTaskFrame(frame, state);
      }
    },
    [isCouplingMode, layout, couplings, rowById, tasksByEntity, figures],
  );
  const getMinimapCellFill = useCallback(
    (row: number, col: number, colors: CanvasThemeColors) => {
      const qid = layout.qidAt[row * layout.cols + col];
      if (qid === undefined) return null;
      const task = isCouplingMode ? undefined : rowById.get(qid);
      return task ? taskStatusColors(task.status, colors).fill : colors.base300;
    },
    [isCouplingMode, layout, rowById],
  );
  const getMinimapItemFill = useCallback(
    (id: string, colors: CanvasThemeColors) =>
      taskStatusColors(rowById.get(id)?.status, colors).fill,
    [rowById],
  );

  const describeEntity = (id: string) => {
    const runs = tasksByEntity[id];
    if (!runs) return "";
    const entity = isCouplingMode ? "Coupling" : "Qubit";
    return withWarningCount(taskTileLabel(entity, id, rowById.get(id)?.status, runs.length), runs);
  };

  if (rowById.size === 0) {
    return (
      <div className="mt-4 flex items-center justify-center rounded-box border border-dashed border-base-300 py-12 text-sm text-base-content/60">
        No {isCouplingMode ? "coupling" : "one-qubit"} tasks to display in topology view
      </div>
    );
  }

  const entityTasks = selectedId !== null ? (allTasksByEntity[selectedId] ?? NO_TASKS) : NO_TASKS;
  const shownItem = (id: string) => (itemIds.has(id) ? id : null);

  return (
    <>
      <ChipCanvasViewport
        rows={layout.rows}
        cols={layout.cols}
        ariaLabel={`Execution ${isCouplingMode ? "coupling" : "qubit"} topology canvas`}
        draw={draw}
        items={items}
        selectedId={selectedId}
        onSelectedIdChange={select}
        onItemActivate={(_, source) => {
          if (source !== "keyboard") return false;
          setDetailOpen(true);
          return true;
        }}
        getMinimapCellFill={getMinimapCellFill}
        getMinimapItemFill={isCouplingMode ? getMinimapItemFill : undefined}
        renderTooltip={describeEntity}
        describeItem={describeEntity}
        onSearch={(query) =>
          resolveChipCanvasSearch(query, {
            muxGroups: layout.muxGroups,
            qubitItem: (qid) => (isCouplingMode ? null : shownItem(String(qid))),
            qubitCell: layout.cellOf,
            couplingItem: (a, b) => (isCouplingMode ? shownItem(couplingPairKey(a, b)) : null),
          })
        }
        searchLabel={isCouplingMode ? "Jump to coupling, qubit, or MUX" : "Jump to qubit or MUX"}
        searchPlaceholder={isCouplingMode ? "0-1, Q12, or MUX 3" : "Q12 or MUX 3"}
        aside={
          selectedId !== null && (
            <ExecutionTaskInspector
              topologyMode={topologyMode}
              entityId={selectedId}
              status={rowById.get(selectedId)?.status}
              tasks={tasksByEntity[selectedId]}
              entityTasks={entityTasks}
              onOpenDetails={() => setDetailOpen(true)}
              onClose={() => select(null)}
            />
          )
        }
      />

      {detailOpen && selectedId !== null && (
        <ExecutionTaskDetailModal
          key={`${selectedId}:${occurrenceKey}`}
          isOpen
          tasks={entityTasks}
          initialTaskIndex={resolveInitialTaskIndex(entityTasks, keyByTask, occurrenceKey)}
          qid={selectedId}
          chipId={chipId}
          executionId={executionId}
          executionName={executionName}
          executionStatus={executionStatus}
          onClose={() => setDetailOpen(false)}
        />
      )}
    </>
  );
}
