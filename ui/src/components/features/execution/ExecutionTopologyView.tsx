"use client";

import { useCallback, useEffect, useMemo, useRef, useState, memo, type KeyboardEvent } from "react";
import { TransformWrapper, TransformComponent } from "react-zoom-pan-pinch";

import type { Task } from "@/schemas";

import { useGetChip } from "@/client/chip/chip";
import { TaskFigure } from "@/components/charts/TaskFigure";
import { ExecutionTaskDetailModal } from "@/components/features/execution/ExecutionTaskDetailModal";
import {
  type TopologyMode,
  buildTaskOccurrences,
  filterTaskGroupsByOccurrence,
  groupTasksByEntity,
  resolveInitialTaskIndex,
} from "@/components/features/execution/executionTopologyTasks";
import { GridFullscreenButton } from "@/components/ui/GridFullscreenButton";
import { GridZoomControls } from "@/components/ui/GridZoomControls";
import {
  TaskTileStatusMark,
  taskTileLabel,
  taskTileStatusFill,
} from "@/components/ui/TaskTileStatus";
import { taskWarningsLabel } from "@/components/ui/TaskWarnings";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/Tooltip";
import { useGridLayout } from "@/hooks/useGridLayout";
import { usePanClickGuard } from "@/hooks/usePanClickGuard";
import { useTopologyConfig } from "@/hooks/useTopologyConfig";
import { getQubitGridPosition, type TopologyLayoutParams } from "@/lib/utils/grid-position";
import { calculateGridContainerWidth } from "@/lib/utils/grid-layout";
import {
  buildMuxCellMap,
  clipMuxBoxes,
  muxLabelAreaClass,
  type MuxGroupBox,
} from "@/lib/utils/mux-groups";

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
  isFullscreen?: boolean;
  onToggleFullscreen: () => void;
}

// Aggregate status: worst status wins
function aggregateStatus(tasks: Task[]): string {
  if (tasks.some((t) => t.status === "failed")) return "failed";
  if (tasks.some((t) => t.status === "running")) return "running";
  if (tasks.every((t) => t.status === "completed")) return "completed";
  return "pending";
}

/** A tile keeps its status fill; quality warnings show up in its tooltip and accessible name. */
function withWarningCount(label: string, tasks: Task[]): string {
  const count = tasks.reduce((total, task) => total + (task.warnings?.length ?? 0), 0);
  return count > 0 ? `${label} · ${taskWarningsLabel(count)}` : label;
}

const NO_MUX_GROUPS: MuxGroupBox[] = [];

const EmptyCell = memo(function EmptyCell({ muxBgClass }: { muxBgClass: string }) {
  return <div className={`aspect-square bg-base-300/50 rounded-lg ${muxBgClass}`} />;
});

function handleActivationKey(event: KeyboardEvent<HTMLDivElement>, onClick: () => void) {
  if (event.key !== "Enter" && event.key !== " ") return;
  event.preventDefault();
  onClick();
}

interface TopologyCellProps {
  qid: string;
  tasks: Task[];
  figurePath: string | null;
  jsonFigurePath: string | null;
  muxBgClass: string;
  showLabels: boolean;
  showFigures: boolean;
  onClick: () => void;
}

const TopologyCell = memo(function TopologyCell({
  qid,
  tasks,
  figurePath,
  jsonFigurePath,
  muxBgClass,
  showLabels,
  showFigures,
  onClick,
}: TopologyCellProps) {
  if (tasks.length === 0) {
    return (
      <div
        className={`aspect-square bg-base-300 rounded-lg flex items-center justify-center relative ${muxBgClass}`}
      >
        {showLabels && <div className="text-sm font-medium text-base-content/50">{qid}</div>}
      </div>
    );
  }

  const status = tasks.length === 1 ? tasks[0].status : aggregateStatus(tasks);
  const label = withWarningCount(taskTileLabel("Qubit", qid, status, tasks.length), tasks);

  // Zoomed-out: status-colored tile
  if (!showFigures) {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            onClick={onClick}
            aria-label={label}
            className={`aspect-square rounded-lg shadow-sm relative cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-base-content ${taskTileStatusFill(status)} ${muxBgClass}`}
          >
            {showLabels && (
              <div className="absolute top-0.5 left-0.5 bg-black/30 text-white px-0.5 py-px rounded text-[0.5rem] font-medium">
                {qid}
              </div>
            )}
            {showLabels && (
              <TaskTileStatusMark
                status={status}
                variant="tile"
                className="absolute bottom-0.5 right-0.5"
              />
            )}
          </button>
        </TooltipTrigger>
        <TooltipContent>{label}</TooltipContent>
      </Tooltip>
    );
  }

  // Zoomed-in: show figure
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <div
          role="button"
          tabIndex={0}
          onClick={onClick}
          onKeyDown={(event) => handleActivationKey(event, onClick)}
          aria-label={label}
          className={`aspect-square rounded-xl bg-white shadow-xs border border-base-300/60 overflow-hidden transition-colors duration-200 hover:border-primary/40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary relative w-full ${muxBgClass}`}
        >
          {figurePath && (
            <div className="absolute inset-1">
              <TaskFigure
                path={figurePath}
                jsonFigurePath={jsonFigurePath || undefined}
                qid={qid}
                className="w-full h-full object-contain"
                hideExpandButton
              />
            </div>
          )}
          {showLabels && (
            <div className="absolute top-1 left-1 bg-base-100/80 px-1.5 py-0.5 rounded text-xs font-medium">
              {qid}
            </div>
          )}
          <TaskTileStatusMark
            status={status}
            variant="figure"
            className="absolute bottom-1 right-1"
          />
          {tasks.length > 1 && (
            <div className="absolute top-1 right-1 bg-base-100/80 px-1 py-px rounded text-[0.6rem] font-medium">
              {tasks.length}
            </div>
          )}
        </div>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
});

interface CouplingMarkerProps {
  couplingId: string;
  tasks: Task[];
  figurePath: string | null;
  jsonFigurePath: string | null;
  showFigures: boolean;
  cellSize: number;
  left: number;
  top: number;
  onClick: () => void;
}

const CouplingMarker = memo(function CouplingMarker({
  couplingId,
  tasks,
  figurePath,
  jsonFigurePath,
  showFigures,
  cellSize,
  left,
  top,
  onClick,
}: CouplingMarkerProps) {
  const status = tasks.length === 1 ? tasks[0].status : aggregateStatus(tasks);
  const label = withWarningCount(
    taskTileLabel("Coupling", couplingId, status, tasks.length),
    tasks,
  );

  if (!showFigures) {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            onClick={onClick}
            aria-label={label}
            className={`absolute z-20 flex items-center justify-center rounded-md shadow-sm cursor-pointer border border-base-100/70 -translate-x-1/2 -translate-y-1/2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-base-content ${taskTileStatusFill(status)}`}
            style={{
              left,
              top,
              width: Math.max(24, cellSize * 0.44),
              height: Math.max(24, cellSize * 0.44),
            }}
          >
            <TaskTileStatusMark status={status} variant="tile" />
          </button>
        </TooltipTrigger>
        <TooltipContent>{label}</TooltipContent>
      </Tooltip>
    );
  }

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <div
          role="button"
          tabIndex={0}
          onClick={onClick}
          onKeyDown={(event) => handleActivationKey(event, onClick)}
          aria-label={label}
          className="absolute z-20 rounded-xl focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary bg-white shadow-xs border border-base-300/60 overflow-hidden transition-colors duration-200 hover:border-primary/40 -translate-x-1/2 -translate-y-1/2"
          style={{
            left,
            top,
            width: Math.max(48, cellSize * 0.7),
            height: Math.max(48, cellSize * 0.7),
          }}
        >
          {figurePath && (
            <div className="absolute inset-1">
              <TaskFigure
                path={figurePath}
                jsonFigurePath={jsonFigurePath || undefined}
                qid={couplingId}
                className="w-full h-full object-contain"
                hideExpandButton
              />
            </div>
          )}
          <div className="absolute top-1 left-1 bg-base-100/80 px-1.5 py-0.5 rounded text-xs font-medium">
            {couplingId}
          </div>
          <TaskTileStatusMark
            status={status}
            variant="figure"
            className="absolute bottom-1 right-1"
          />
          {tasks.length > 1 && (
            <div className="absolute top-1 right-1 bg-base-100/80 px-1 py-px rounded text-[0.6rem] font-medium">
              {tasks.length}
            </div>
          )}
        </div>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
});

/**
 * Chip topology grid for one execution, with a detail modal listing every task
 * the clicked qubit or coupling ran
 */
export function ExecutionTopologyView({
  chipId,
  executionId,
  executionName,
  executionStatus,
  tasks,
  topologyMode,
  occurrenceKey,
  isFullscreen,
  onToggleFullscreen,
}: ExecutionTopologyViewProps) {
  const [selectedEntityId, setSelectedEntityId] = useState<string | null>(null);
  const panClickGuard = usePanClickGuard();
  const [currentScale, setCurrentScale] = useState(1);
  const lodTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Get chip data to derive topology_id
  const { data: chipData } = useGetChip(chipId, {
    query: { staleTime: Infinity, gcTime: Infinity, enabled: !!chipId },
  });

  const chipSize = chipData?.data?.size ?? 64;
  const topologyId = chipData?.data?.topology_id ?? `square-lattice-mux-${chipSize}`;

  // Get topology config
  const {
    muxSize = 2,
    hasMux = false,
    layoutType = "grid",
    showMuxBoundaries = false,
    qubits: topologyQubits,
    gridSize: topologyGridSize,
    muxGroups = NO_MUX_GROUPS,
  } = useTopologyConfig(topologyId) ?? {};

  // Cell -> MUX box, so boundaries follow the topology's actual MUX groups
  const muxCellMap = useMemo(
    () => buildMuxCellMap(muxGroups, topologyQubits),
    [muxGroups, topologyQubits],
  );

  const defaultGridSize = Math.ceil(Math.sqrt(chipSize));

  // Calculate grid dimensions
  const { gridRows, gridCols } = useMemo(() => {
    if (topologyQubits) {
      let maxRow = 0;
      let maxCol = 0;
      Object.values(topologyQubits).forEach((pos) => {
        if (pos.row > maxRow) maxRow = pos.row;
        if (pos.col > maxCol) maxCol = pos.col;
      });
      return { gridRows: maxRow + 1, gridCols: maxCol + 1 };
    }
    const size = topologyGridSize ?? defaultGridSize;
    return { gridRows: size, gridCols: size };
  }, [topologyQubits, topologyGridSize, defaultGridSize]);

  const gridSize = Math.max(gridRows, gridCols);

  const layoutParams: TopologyLayoutParams = useMemo(
    () => ({
      muxEnabled: hasMux,
      muxSize,
      gridSize,
      layoutType,
    }),
    [hasMux, muxSize, gridSize, layoutType],
  );

  const allTasksByEntity = useMemo(() => groupTasksByEntity(tasks), [tasks]);
  const { keyByTask } = useMemo(
    () => buildTaskOccurrences(tasks, topologyMode),
    [tasks, topologyMode],
  );

  const oneQTasksByQid = useMemo(
    () =>
      topologyMode === "1q"
        ? filterTaskGroupsByOccurrence(allTasksByEntity.oneQubit, keyByTask, occurrenceKey)
        : {},
    [allTasksByEntity, keyByTask, occurrenceKey, topologyMode],
  );

  const couplingTasksByQid = useMemo(
    () =>
      topologyMode === "2q"
        ? filterTaskGroupsByOccurrence(allTasksByEntity.coupling, keyByTask, occurrenceKey)
        : {},
    [allTasksByEntity, keyByTask, occurrenceKey, topologyMode],
  );

  // Build grid positions for all qids
  const gridPositions = useMemo(() => {
    const positions: Record<string, { row: number; col: number }> = {};
    if (topologyQubits) {
      Object.entries(topologyQubits).forEach(([qid, position]) => {
        positions[qid] = position;
      });
      return positions;
    }
    for (let index = 0; index < chipSize; index += 1) {
      const qid = String(index);
      positions[qid] = getQubitGridPosition(qid, layoutParams);
    }
    return positions;
  }, [chipSize, topologyQubits, layoutParams]);

  const qidByPosition = useMemo(() => {
    const map: Record<string, string> = {};
    Object.entries(gridPositions).forEach(([qid, position]) => {
      map[`${position.row}:${position.col}`] = qid;
    });
    return map;
  }, [gridPositions]);

  // Responsive grid sizing
  const { containerRef, cellSize, isMobile, viewportHeight, gap, padding } = useGridLayout({
    cols: gridCols,
    rows: gridRows,
    reservedHeight: isFullscreen ? { mobile: 200, desktop: 220 } : { mobile: 300, desktop: 350 },
    deps: [oneQTasksByQid, couplingTasksByQid, topologyMode, topologyQubits, isFullscreen],
  });

  const MIN_FIGURE_CELL_SIZE = 60;
  const baseCellSize = Math.max(cellSize, MIN_FIGURE_CELL_SIZE);

  const handleTransform = useCallback((_: unknown, state: { scale: number }) => {
    if (lodTimeoutRef.current) {
      clearTimeout(lodTimeoutRef.current);
    }
    lodTimeoutRef.current = setTimeout(() => {
      setCurrentScale((prev) => (Math.abs(prev - state.scale) > 0.05 ? state.scale : prev));
    }, 100);
  }, []);

  useEffect(() => {
    return () => {
      if (lodTimeoutRef.current) clearTimeout(lodTimeoutRef.current);
    };
  }, []);

  const effectiveCellSize = baseCellSize * currentScale;
  const showLabels = effectiveCellSize >= 20;
  const showFigures = effectiveCellSize >= 50;

  const selectedTasks = useMemo(() => {
    if (!selectedEntityId) return null;
    const entityTasks =
      topologyMode === "2q"
        ? allTasksByEntity.coupling[selectedEntityId]
        : allTasksByEntity.oneQubit[selectedEntityId];
    return entityTasks ?? [];
  }, [allTasksByEntity, selectedEntityId, topologyMode]);

  const initialTaskIndex = useMemo(
    () => (selectedTasks ? resolveInitialTaskIndex(selectedTasks, keyByTask, occurrenceKey) : 0),
    [selectedTasks, keyByTask, occurrenceKey],
  );

  const visibleTaskGroups = topologyMode === "2q" ? couplingTasksByQid : oneQTasksByQid;
  const hasVisibleTasks = Object.keys(visibleTaskGroups).length > 0;

  const gridContent = (
    <div
      className="grid bg-base-200/50 rounded-[var(--radius-box)] relative"
      style={{
        gap: `${gap}px`,
        padding: `${padding / 2}px`,
        gridTemplateColumns: `repeat(${gridCols}, minmax(${baseCellSize}px, 1fr))`,
        gridTemplateRows: `repeat(${gridRows}, minmax(${baseCellSize}px, 1fr))`,
        width: calculateGridContainerWidth(gridCols, baseCellSize, isMobile, viewportHeight),
      }}
    >
      {Array.from({ length: gridRows * gridCols }).map((_, index) => {
        const row = Math.floor(index / gridCols);
        const col = index % gridCols;

        const muxBox = muxCellMap.get(`${row},${col}`);
        const muxBgClass =
          hasMux && showMuxBoundaries && muxBox
            ? muxBox.isEven
              ? "ring-2 ring-inset ring-primary/20"
              : "ring-2 ring-inset ring-secondary/20"
            : "";

        const qid = qidByPosition[`${row}:${col}`];

        if (!qid) {
          return <EmptyCell key={`empty-${index}`} muxBgClass={muxBgClass} />;
        }

        const qidTasks = topologyMode === "1q" ? oneQTasksByQid[qid] || [] : [];
        // The selected occurrence's run supplies the figure
        const repTask = qidTasks[0];
        const figurePath = repTask
          ? Array.isArray(repTask.figure_path)
            ? repTask.figure_path[0]
            : repTask.figure_path || null
          : null;
        const jsonFigurePath = repTask
          ? Array.isArray(repTask.json_figure_path)
            ? repTask.json_figure_path[0]
            : repTask.json_figure_path || null
          : null;

        return (
          <TopologyCell
            key={qid}
            qid={qid}
            tasks={qidTasks}
            figurePath={figurePath}
            jsonFigurePath={jsonFigurePath}
            muxBgClass={muxBgClass}
            showLabels={showLabels}
            showFigures={showFigures}
            onClick={() => setSelectedEntityId(qid)}
          />
        );
      })}

      {/* MUX labels overlay */}
      {hasMux && showMuxBoundaries && showLabels && (
        <div
          className="absolute inset-0 pointer-events-none z-10 hidden md:block"
          style={{ padding: `${padding / 2}px` }}
        >
          <div
            className="grid w-full h-full"
            style={{
              gap: `${gap}px`,
              gridTemplateColumns: `repeat(${gridCols}, minmax(${baseCellSize}px, 1fr))`,
              gridTemplateRows: `repeat(${gridRows}, minmax(${baseCellSize}px, 1fr))`,
            }}
          >
            {clipMuxBoxes(muxGroups, { row: 0, col: 0, rows: gridRows, cols: gridCols }).map(
              (box) => (
                <div
                  key={box.muxId}
                  className={muxLabelAreaClass(box)}
                  style={{
                    gridColumn: `${box.col + 1} / span ${box.cols}`,
                    gridRow: `${box.row + 1} / span ${box.rows}`,
                  }}
                >
                  <div className="text-[0.45rem] md:text-[0.6rem] font-medium text-base-content/30 bg-base-100/60 px-1 py-px rounded border border-base-content/5">
                    MUX{box.muxId}
                  </div>
                </div>
              ),
            )}
          </div>
        </div>
      )}

      {topologyMode === "2q" &&
        Object.entries(couplingTasksByQid).map(([couplingId, couplingTasks]) => {
          const [first, second] = couplingId.split("-");
          const firstPosition = first ? gridPositions[first] : undefined;
          const secondPosition = second ? gridPositions[second] : undefined;
          if (!firstPosition || !secondPosition) return null;

          const centerCol = (firstPosition.col + secondPosition.col) / 2;
          const centerRow = (firstPosition.row + secondPosition.row) / 2;
          const left = padding / 2 + centerCol * (baseCellSize + gap) + baseCellSize / 2;
          const top = padding / 2 + centerRow * (baseCellSize + gap) + baseCellSize / 2;
          const repTask = couplingTasks[0];
          const figurePath = repTask
            ? Array.isArray(repTask.figure_path)
              ? repTask.figure_path[0]
              : repTask.figure_path || null
            : null;
          const jsonFigurePath = repTask
            ? Array.isArray(repTask.json_figure_path)
              ? repTask.json_figure_path[0]
              : repTask.json_figure_path || null
            : null;

          return (
            <CouplingMarker
              key={couplingId}
              couplingId={couplingId}
              tasks={couplingTasks}
              figurePath={figurePath}
              jsonFigurePath={jsonFigurePath}
              showFigures={showFigures}
              cellSize={baseCellSize}
              left={left}
              top={top}
              onClick={() => setSelectedEntityId(couplingId)}
            />
          );
        })}
    </div>
  );

  return (
    <div
      className={`flex flex-col h-full space-y-2 w-full ${
        isFullscreen ? "flex-1 min-h-0" : "max-w-4xl mx-auto"
      }`}
    >
      <div
        ref={containerRef}
        className="flex-1 relative overflow-hidden flex justify-center bg-base-200/30 border-2 border-dashed border-base-300 rounded-lg"
        style={{ padding: `${Math.max(4, padding / 4)}px` }}
      >
        <GridFullscreenButton isFullscreen={isFullscreen} onToggle={onToggleFullscreen} />
        {hasVisibleTasks ? (
          <TransformWrapper
            initialScale={1}
            minScale={0.3}
            maxScale={4}
            wheel={{ step: 0.08 }}
            pinch={{ step: 5 }}
            doubleClick={{ mode: "zoomIn", step: 0.7 }}
            panning={{ velocityDisabled: true }}
            smooth={false}
            limitToBounds={false}
            centerOnInit
            onTransform={handleTransform}
          >
            <GridZoomControls isFullscreen={isFullscreen} className="top-12" />
            <TransformComponent
              contentProps={panClickGuard}
              wrapperStyle={{
                width: "100%",
                height: isFullscreen ? "100%" : undefined,
                minHeight: isFullscreen ? undefined : "520px",
                overflow: "hidden",
              }}
              contentStyle={{
                display: "flex",
                justifyContent: "center",
                alignItems: "center",
              }}
            >
              {gridContent}
            </TransformComponent>
          </TransformWrapper>
        ) : (
          <div className="flex flex-col items-center justify-center py-12 text-base-content/50">
            <p className="text-sm">
              No {topologyMode === "2q" ? "coupling" : "one-qubit"} tasks to display in topology
              view
            </p>
          </div>
        )}
      </div>

      {selectedEntityId && selectedTasks && (
        <ExecutionTaskDetailModal
          key={`${selectedEntityId}:${occurrenceKey}`}
          isOpen={!!selectedEntityId}
          tasks={selectedTasks}
          initialTaskIndex={initialTaskIndex}
          qid={selectedEntityId}
          chipId={chipId}
          executionId={executionId}
          executionName={executionName}
          executionStatus={executionStatus}
          onClose={() => setSelectedEntityId(null)}
        />
      )}
    </div>
  );
}
