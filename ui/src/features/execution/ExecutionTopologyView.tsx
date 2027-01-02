import { useCallback, useMemo, useState } from "react";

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
import {
  type CanvasItemMark,
  drawItemMarks,
  itemMarkFill,
} from "@/components/canvas/itemMarksDraw";
import { drawQubitTaskFrame } from "@/components/canvas/qubitTaskCanvasDraw";
import { taskStatusColors } from "@/components/canvas/taskCanvasDraw";
import { useCanvasFigureCache } from "@/components/canvas/useCanvasFigureCache";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";
import { taskTileLabel } from "@/components/ui/TaskTileStatus";
import { taskWarningsLabel } from "@/components/ui/TaskWarnings";
import { ExecutionPlanInspector } from "@/features/execution/ExecutionPlanInspector";
import { ExecutionPlanLegend } from "@/features/execution/ExecutionPlanLegend";
import { ExecutionTaskDetailModal } from "@/features/execution/ExecutionTaskDetailModal";
import { ExecutionTaskInspector } from "@/features/execution/ExecutionTaskInspector";
import type { TargetPlanEntities } from "@/features/execution/executionTargetPlan";
import {
  type TopologyMode,
  buildTaskOccurrences,
  filterTaskGroupsByOccurrence,
  groupTasksByEntity,
} from "@/features/execution/executionTopologyTasks";
import { useEntityTaskRows } from "@/features/execution/useEntityTaskRows";
import { useChipCanvasLayout } from "@/hooks/useChipCanvasLayout";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";

interface ExecutionTopologyViewProps {
  chipId: string;
  /** The execution's own ID, not a flow-run alias of it. */
  executionId: string;
  executionName?: string;
  /** The execution's status; a task result is diagnosed only once the execution ended. */
  executionStatus?: string | null;
  /** Runs of the call the occurrence belongs to, oldest first. */
  tasks: ChipTaskRow[];
  /** How often to reload the selected entity's tasks while the execution runs. */
  pollInterval: number | false;
  topologyMode: TopologyMode;
  /** Key of the workflow task occurrence to draw, from `buildTaskOccurrences`. */
  occurrenceKey: string;
  /** The entities the step's target plan selected and left out, or null without a plan. */
  plan?: TargetPlanEntities | null;
  /** Whether the plan is drawn over the results. */
  planShown?: boolean;
  onPlanShownChange?: (shown: boolean) => void;
  /**
   * The entity selected on the page, shown when it is on the canvas. Given, the page owns the
   * selection and is told of every change; absent, the view keeps its own.
   */
  selectedTarget?: string | null;
  onSelectTarget?: (id: string | null) => void;
}

const NO_QIDS: string[] = [];
const NO_TASKS: ChipTaskRow[] = [];
const NO_MARKS: ReadonlyMap<string, CanvasItemMark> = new Map();

/**
 * What the plan adds to each entity's result. A result always stays visible: a failed one is
 * outlined, and only an entity without a result is drawn as excluded or as awaiting one.
 */
function planMarks(
  plan: TargetPlanEntities,
  rowById: ReadonlyMap<string, ChipTaskRow>,
): ReadonlyMap<string, CanvasItemMark> {
  const marks = new Map<string, CanvasItemMark>();
  for (const id of plan.excluded.keys()) if (!rowById.has(id)) marks.set(id, "excluded");
  for (const id of plan.selected) if (!rowById.has(id)) marks.set(id, "awaiting");
  for (const [id, row] of rowById) if (row.status === "failed") marks.set(id, "failed");
  return marks;
}

// Aggregate status: worst status wins
function aggregateStatus(tasks: ChipTaskRow[]): string {
  if (tasks.some((t) => t.status === "failed")) return "failed";
  if (tasks.some((t) => t.status === "running")) return "running";
  if (tasks.every((t) => t.status === "completed")) return "completed";
  return "pending";
}

/** An entity keeps its status color; quality warnings show up in its tooltip and accessible name. */
function withWarningCount(label: string, tasks: ChipTaskRow[]): string {
  const count = tasks.reduce((total, task) => total + (task.warnings?.length ?? 0), 0);
  return count > 0 ? `${label} · ${taskWarningsLabel(count)}` : label;
}

const unorderedCouplingLabel = (coupling: CanvasCoupling) => coupling.id;

/**
 * Chip topology canvas for one execution. Each qubit or coupling that ran the selected
 * occurrence shows its result; selecting one opens a side inspector, and from there (or with
 * Enter) a detail modal listing every task it ran in the execution. The step's target plan can be
 * drawn over the results, which adds the entities it left out and why.
 */
export function ExecutionTopologyView({
  chipId,
  executionId,
  executionName,
  executionStatus,
  tasks,
  pollInterval,
  topologyMode,
  occurrenceKey,
  plan = null,
  planShown = false,
  onPlanShownChange,
  selectedTarget,
  onSelectTarget,
}: ExecutionTopologyViewProps) {
  const isCouplingMode = topologyMode === "2q";
  const isControlled = selectedTarget !== undefined;
  const [ownSelectedId, setOwnSelectedId] = useState<string | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);
  const viewKey = `${executionId}:${topologyMode}:${occurrenceKey}`;
  const [selectionViewKey, setSelectionViewKey] = useState(viewKey);
  const select = (id: string | null) => {
    setOwnSelectedId(id);
    onSelectTarget?.(id);
    setDetailOpen(false);
  };

  const { data: chipData } = useGetChip(chipId, {
    query: { staleTime: Infinity, gcTime: Infinity, enabled: !!chipId },
  });
  const chipSize = chipData?.data?.size ?? 64;
  const topologyId = chipData?.data?.topology_id ?? `square-lattice-mux-${chipSize}`;
  const layout = useChipCanvasLayout(topologyId, Math.ceil(Math.sqrt(chipSize)), NO_QIDS);

  const tasksByEntity = useMemo(() => {
    const { oneQubit, coupling } = groupTasksByEntity(tasks);
    const { keyByTask } = buildTaskOccurrences(tasks, topologyMode);
    return filterTaskGroupsByOccurrence(
      isCouplingMode ? coupling : oneQubit,
      keyByTask,
      occurrenceKey,
    );
  }, [tasks, topologyMode, isCouplingMode, occurrenceKey]);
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

  const shownPlan = planShown ? plan : null;
  const marks = useMemo(
    () => (shownPlan ? planMarks(shownPlan, rowById) : NO_MARKS),
    [shownPlan, rowById],
  );

  const placed = useCallback(
    (ids: Iterable<string>) => placeCouplings(pairsFromCouplingIds(ids), false, layout.cellOf),
    [layout],
  );
  const couplings = useMemo(
    () => (isCouplingMode ? placed(rowById.keys()) : []),
    [isCouplingMode, rowById, placed],
  );
  const items = useMemo((): ChipCanvasItem[] => {
    if (isCouplingMode) {
      const shown =
        marks.size > 0 ? placed(new Set([...rowById.keys(), ...marks.keys()])) : couplings;
      return couplingItems(shown, COUPLING_TASK_HALF_WIDTH, COUPLING_TASK_HALF_HEIGHT);
    }
    return layout.qidAt.flatMap((qid, index) =>
      qid !== undefined && (rowById.has(qid) || marks.has(qid))
        ? {
            id: qid,
            row: Math.floor(index / layout.cols),
            col: index % layout.cols,
            halfWidth: 0.5,
            halfHeight: 0.5,
          }
        : [],
    );
  }, [isCouplingMode, couplings, layout, rowById, marks, placed]);
  const itemIds = useMemo(() => new Set(items.map((item) => item.id)), [items]);

  // The view's own selection belongs to the view it was made in and ends when its entity leaves
  // the canvas. It is cleared, not just hidden, so it cannot reopen by itself when the entity
  // comes back. The page's selection outlives the view: it is shown whenever its entity is drawn.
  if (
    !isControlled &&
    (selectionViewKey !== viewKey || (ownSelectedId !== null && !itemIds.has(ownSelectedId)))
  ) {
    setSelectionViewKey(viewKey);
    select(null);
  }
  const resolveTargetId = (target: string | null): string | null => {
    if (target === null) return null;
    if (itemIds.has(target)) return target;
    if (isCouplingMode) {
      for (const [first, second] of pairsFromCouplingIds([target])) {
        const canonical = couplingPairKey(first, second);
        if (itemIds.has(canonical)) return canonical;
      }
    }
    return null;
  };
  const selectedId = isControlled ? resolveTargetId(selectedTarget) : ownSelectedId;

  // Only the runs of one call are loaded for the canvas; the entity's other tasks follow once it
  // is selected.
  const selectedRuns = selectedId !== null ? (tasksByEntity[selectedId] ?? NO_TASKS) : NO_TASKS;
  const entity = useEntityTaskRows(executionId, selectedRuns, pollInterval);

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
      if (marks.size > 0) drawItemMarks(frame, items, (id) => marks.get(id));
    },
    [isCouplingMode, layout, couplings, rowById, tasksByEntity, figures, items, marks],
  );
  const getMinimapCellFill = useCallback(
    (row: number, col: number, colors: CanvasThemeColors) => {
      const qid = layout.qidAt[row * layout.cols + col];
      if (qid === undefined) return null;
      if (isCouplingMode) return colors.base300;
      const task = rowById.get(qid);
      if (task) return taskStatusColors(task.status, colors).fill;
      const mark = marks.get(qid);
      return mark ? itemMarkFill(mark, colors) : colors.base300;
    },
    [isCouplingMode, layout, rowById, marks],
  );
  const getMinimapItemFill = useCallback(
    (id: string, colors: CanvasThemeColors) => {
      const mark = rowById.has(id) ? undefined : marks.get(id);
      return mark
        ? itemMarkFill(mark, colors)
        : taskStatusColors(rowById.get(id)?.status, colors).fill;
    },
    [rowById, marks],
  );

  const describeEntity = (id: string) => {
    const runs = tasksByEntity[id];
    const entity = isCouplingMode ? "Coupling" : "Qubit";
    const exclusions = shownPlan?.excluded.get(id) ?? [];
    const selected = shownPlan?.selected.has(id) ?? false;
    if (!runs && !selected) {
      return exclusions.length > 0
        ? `${entity} ${id}: excluded · ${exclusions.map(({ reason }) => reason).join(" · ")}`
        : "";
    }
    const result = runs
      ? withWarningCount(taskTileLabel(entity, id, rowById.get(id)?.status, runs.length), runs)
      : `${entity} ${id}: selected, no result`;
    // The other direction of a coupling that ran may have been left out.
    return [
      result,
      ...exclusions.map(({ target, reason }) => `${target} excluded: ${reason}`),
    ].join(" · ");
  };

  if (rowById.size === 0 && !plan) {
    return (
      <div className="mt-4 flex items-center justify-center rounded-box border border-dashed border-base-300 py-12 text-sm text-base-content/60">
        No {isCouplingMode ? "coupling" : "one-qubit"} tasks to display in topology view
      </div>
    );
  }

  const shownItem = (id: string) => (itemIds.has(id) ? id : null);

  return (
    <>
      <ChipCanvasViewport
        rows={layout.rows}
        cols={layout.cols}
        ariaLabel={`Execution ${isCouplingMode ? "coupling" : "qubit"} topology canvas`}
        draw={draw}
        items={items}
        banner={
          plan && (
            <ExecutionPlanLegend
              plan={plan}
              marks={marks}
              isCouplingMode={isCouplingMode}
              shown={planShown}
              onShownChange={onPlanShownChange}
            />
          )
        }
        selectedId={selectedId}
        onSelectedIdChange={select}
        onItemActivate={(id, source) => {
          if (source !== "keyboard" || !rowById.has(id)) return false;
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
          selectedId !== null &&
          (selectedRuns.length === 0 ? (
            <ExecutionPlanInspector
              isCoupling={isCouplingMode}
              entityId={selectedId}
              exclusions={shownPlan?.excluded.get(selectedId) ?? []}
              isSelected={shownPlan?.selected.has(selectedId) ?? false}
              onClose={() => select(null)}
            />
          ) : (
            <ExecutionTaskInspector
              topologyMode={topologyMode}
              entityId={selectedId}
              status={rowById.get(selectedId)?.status}
              tasks={selectedRuns}
              entity={entity}
              onOpenDetails={() => setDetailOpen(true)}
              onClose={() => select(null)}
            />
          ))
        }
      />

      {detailOpen && selectedId !== null && selectedRuns.length > 0 && !entity.isLoading && (
        <ExecutionTaskDetailModal
          key={`${selectedId}:${occurrenceKey}`}
          isOpen
          tasks={entity.tasks}
          initialTaskIndex={Math.max(
            0,
            entity.tasks.findIndex((task) => task.task_id === selectedRuns[0]?.task_id),
          )}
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
