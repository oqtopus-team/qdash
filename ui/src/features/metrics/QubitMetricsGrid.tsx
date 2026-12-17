import { useMemo, useState, useRef, useCallback, memo } from "react";

import { GitBranch } from "lucide-react";

import { gridFullscreenPanelClass } from "@/components/ui/GridFullscreenButton";
import { LineageButton } from "@/features/provenance/ParameterLineageDialog";
import {
  GridRegionBackBar,
  GridTemplateRegionOverlay,
  GridViewModeSwitch,
  GridViewport,
} from "@/components/ui/GridViewControls";
import { RegionZoomToggle } from "@/components/ui/RegionZoomToggle";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/Tooltip";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { useFullscreenPanel } from "@/hooks/useFullscreenPanel";
import { useGridLayout } from "@/hooks/useGridLayout";
import { useGridViewState } from "@/hooks/useGridViewState";
import { usePanClickGuard } from "@/hooks/usePanClickGuard";
import { useTopologyConfig } from "@/hooks/useTopologyConfig";
import {
  buildMuxCellMap,
  clipMuxBoxes,
  muxLabelAreaClass,
  type MuxGroupBox,
} from "@/lib/utils/mux-groups";
import { pickColor } from "@/lib/utils/color-scale";
import { getQubitGridPosition, type TopologyLayoutParams } from "@/lib/utils/grid-position";
import { calculateGridContainerWidth, cellFontSize } from "@/lib/utils/grid-layout";

import { QubitMetricHistoryModal } from "./QubitMetricHistoryModal";

interface MetricValue {
  value: number | null;
  task_id?: string | null;
  execution_id?: string | null;
  stddev?: number | null;
}

const NO_MUX_GROUPS: MuxGroupBox[] = [];

interface QubitMetricsGridProps {
  metricData: { [key: string]: MetricValue } | null;
  title: string;
  metricKey: string;
  unit: string;
  /** Factor from the raw API value to `unit`, used by the history modal. */
  scale?: number;
  colorScale: {
    min: number;
    max: number;
    colors: string[];
  };
  gridSize?: number;
  chipId: string;
  topologyId: string;
  selectedDate: string;
  /** Optional ISO timestamp bounds to restrict the history modal. */
  startAt?: string | null;
  endAt?: string | null;
}

interface SelectedQubitInfo {
  qid: string;
  metric: MetricValue;
}

// Font sizes scale linearly with cellSize so the text-to-cell ratio is
// constant across devices.
function getCellFontSizes(cellSize: number): {
  labelSize: string;
  valueSize: string;
  unitSize: string;
  /** Whether stddev and unit should be hidden to save space */
  hideExtras: boolean;
} {
  return {
    labelSize: cellFontSize(cellSize, 0.17),
    valueSize: cellFontSize(cellSize, 0.23),
    unitSize: cellFontSize(cellSize, 0.14),
    hideExtras: cellSize < 40,
  };
}

// Memoized grid cell component for performance
interface GridCellProps {
  qid: string;
  value: number | null;
  stddev?: number | null;
  bgColor: string | null;
  unit: string;
  muxBgClass: string;
  showLabels: boolean;
  showValues: boolean;
  showUnits: boolean;
  cellSize: number;
  /** Called with the cell's qid; one stable function for every cell, so `memo` holds. */
  onSelect: (qid: string) => void;
}

/** Renders a single qubit cell with its QID label, metric value, and hover tooltip. */
const GridCell = memo(function GridCell({
  qid,
  value,
  stddev,
  bgColor,
  unit,
  muxBgClass,
  showLabels,
  showValues,
  showUnits,
  cellSize,
  onSelect,
}: GridCellProps) {
  const onClick = () => onSelect(qid);
  const fontSizes = getCellFontSizes(cellSize);
  // When cells are small, hide stddev and unit to prevent text from being crushed
  const effectiveShowUnits = showUnits && !fontSizes.hideExtras;
  const tooltipLabel =
    value !== null && value !== undefined
      ? `${qid}: ${value.toFixed(4)}${stddev != null ? ` ± ${stddev.toFixed(4)}` : ""} ${unit}`
      : `${qid}: No data`;

  return (
    <Tooltip disableHoverableContent>
      <TooltipTrigger asChild>
        <button
          type="button"
          onClick={onClick}
          className={`aspect-square rounded-lg shadow-xs flex flex-col items-center justify-center relative cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-base-content ${
            !bgColor ? "bg-base-300/50" : ""
          } ${muxBgClass}`}
          style={{
            backgroundColor: bgColor || undefined,
          }}
        >
          {/* QID Label */}
          {showLabels && (
            <div
              className={`absolute top-0.5 left-0.5 px-0.5 py-px rounded font-medium shadow-sm leading-tight ${
                value !== null && value !== undefined
                  ? "bg-black/30 text-white"
                  : "bg-base-content/20 text-base-content"
              }`}
              style={{ fontSize: fontSizes.labelSize }}
            >
              {qid}
            </div>
          )}

          {/* Unit Label */}
          {showLabels && effectiveShowUnits && (
            <div
              className="absolute top-0.5 right-1 text-white/90 font-medium drop-shadow leading-tight"
              style={{ fontSize: fontSizes.unitSize }}
            >
              ({unit})
            </div>
          )}

          {/* Value Display */}
          {value !== null && value !== undefined && showValues && (
            <div
              className="flex flex-col items-center justify-center h-full leading-tight"
              style={{
                paddingTop: showLabels ? cellFontSize(cellSize, 0.22) : undefined,
              }}
            >
              <div
                className="font-medium text-white drop-shadow-md"
                style={{ fontSize: fontSizes.valueSize }}
              >
                {value.toFixed(2)}
              </div>
              {stddev != null && effectiveShowUnits && (
                <div
                  className="text-white/80 font-medium drop-shadow"
                  style={{ fontSize: fontSizes.unitSize }}
                >
                  ± {stddev.toFixed(2)}
                </div>
              )}
            </div>
          )}

          {/* No data indicator */}
          {(value === null || value === undefined) && showValues && (
            <div
              className="flex flex-col items-center justify-center h-full leading-tight"
              style={{
                paddingTop: showLabels ? cellFontSize(cellSize, 0.22) : undefined,
              }}
            >
              <div
                className="text-base-content/40 font-medium"
                style={{ fontSize: fontSizes.valueSize }}
              >
                N/A
              </div>
            </div>
          )}
        </button>
      </TooltipTrigger>
      <TooltipContent className="tabular-nums">{tooltipLabel}</TooltipContent>
    </Tooltip>
  );
});

// Empty cell component
const EmptyCell = memo(function EmptyCell({ muxBgClass }: { muxBgClass: string }) {
  return <div className={`aspect-square bg-base-300/50 rounded-lg ${muxBgClass}`} />;
});

/**
 * Chip grid of per-qubit metric values with Lock (region selection) and Zoom (pan/zoom) view modes.
 */
export function QubitMetricsGrid({
  metricData,
  title,
  metricKey,
  unit,
  scale,
  colorScale,
  gridSize = 8,
  chipId,
  topologyId,
  startAt,
  endAt,
}: QubitMetricsGridProps) {
  // Get topology configuration
  const {
    muxSize = 2,
    regionSize = 4,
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

  // Calculate actual grid dimensions from topology qubit positions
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
    const size = topologyGridSize ?? gridSize;
    return { gridRows: size, gridCols: size };
  }, [topologyQubits, topologyGridSize, gridSize]);

  const effectiveGridSize = Math.max(gridRows, gridCols);

  const layoutParams: TopologyLayoutParams = useMemo(
    () => ({
      muxEnabled: hasMux,
      muxSize,
      gridSize: effectiveGridSize,
      layoutType,
    }),
    [hasMux, muxSize, effectiveGridSize, layoutType],
  );

  const isSquareGrid = gridRows === gridCols;
  // View mode state: 'pan-zoom' for DOM with pan/zoom, 'region' for region zoom
  const {
    viewMode,
    changeViewMode,
    zoomMode,
    selectedRegion,
    zoomToRegion,
    showFullGrid,
    hoveredRegion,
    setHoveredRegion,
    regionSelectionEnabled,
    setRegionSelectionEnabled,
  } = useGridViewState(isSquareGrid);

  // LOD state with ref to avoid excessive re-renders
  const [lodLevel, setLodLevel] = useState<"high" | "medium" | "low">("high");
  const lodTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Modal state
  const [selectedQubitInfo, setSelectedQubitInfo] = useState<SelectedQubitInfo | null>(null);
  // Grid layout
  const displayCols = zoomMode === "region" ? regionSize : gridCols;
  const displayRows = zoomMode === "region" ? regionSize : gridRows;
  const { isFullscreen, toggleFullscreen } = useFullscreenPanel();
  const panClickGuard = usePanClickGuard();
  const { containerRef, cellSize, isMobile, viewportHeight, gap, padding } = useGridLayout({
    cols: displayCols,
    rows: displayRows,
    reservedHeight: isFullscreen ? { mobile: 160, desktop: 180 } : { mobile: 300, desktop: 350 },
    deps: [metricData, isFullscreen],
  });

  const isModalOpen = selectedQubitInfo !== null;

  const numRegions = Math.floor(effectiveGridSize / regionSize);

  // Debounced LOD update to avoid excessive re-renders during zoom
  const handleTransform = useCallback((_: unknown, state: { scale: number }) => {
    if (lodTimeoutRef.current) {
      clearTimeout(lodTimeoutRef.current);
    }
    lodTimeoutRef.current = setTimeout(() => {
      const scale = state.scale;
      const newLod = scale >= 0.9 ? "high" : scale >= 0.6 ? "medium" : "low";
      setLodLevel((prev) => (prev !== newLod ? newLod : prev));
    }, 100);
  }, []);

  // Get color for value. A zero min and max means "fit the data".
  const getColor = useCallback(
    (value: number | null, autoMin: number, autoMax: number): string | null => {
      if (value === null || value === undefined) return null;
      const useAuto = colorScale.min === 0 && colorScale.max === 0;
      return pickColor(
        value,
        useAuto ? autoMin : colorScale.min,
        useAuto ? autoMax : colorScale.max,
        colorScale.colors,
      );
    },
    [colorScale],
  );

  // Calculate statistics
  const stats = useMemo(() => {
    if (!metricData) return null;
    const values = Object.values(metricData)
      .map((m) => m.value)
      .filter((v): v is number => v !== null && v !== undefined);
    if (values.length === 0) return null;

    const sum = values.reduce((a, b) => a + b, 0);
    const sortedValues = [...values].sort((a, b) => a - b);
    return {
      count: values.length,
      avg: sum / values.length,
      min: sortedValues[0],
      max: sortedValues[sortedValues.length - 1],
      median: sortedValues[Math.floor(sortedValues.length / 2)],
    };
  }, [metricData]);

  const displayData = useMemo(() => metricData ?? {}, [metricData]);
  const displayCellSize = zoomMode === "region" ? cellSize * 0.9 : cellSize;
  const displayGridStart = useMemo(
    () =>
      selectedRegion
        ? {
            row: selectedRegion.row * regionSize,
            col: selectedRegion.col * regionSize,
          }
        : { row: 0, col: 0 },
    [selectedRegion, regionSize],
  );

  // LOD flags. The locked view draws the grid at its default size, so it ignores the LOD that
  // the last zoom left behind.
  const showLabels = lodLevel !== "low" || viewMode === "region";
  const showValues = lodLevel !== "low" || viewMode === "region";
  const showUnits = lodLevel === "high" || viewMode === "region";

  // "row,col" -> qid, built once instead of scanned for every cell. The first qid at a
  // position wins, as a scan in key order would find it.
  const qidAt = useMemo(() => {
    const map = new Map<string, string>();
    const place = (qid: string, pos: { row: number; col: number }) => {
      const key = `${pos.row},${pos.col}`;
      if (!map.has(key)) map.set(key, qid);
    };
    if (topologyQubits) {
      for (const [qid, pos] of Object.entries(topologyQubits)) place(qid, pos);
    } else {
      for (const qid of Object.keys(displayData)) {
        place(qid, getQubitGridPosition(qid, layoutParams));
      }
    }
    return map;
  }, [topologyQubits, displayData, layoutParams]);

  // Pre-compute grid cells data for memoization
  const gridCellsData = useMemo(() => {
    const cells: Array<{
      index: number;
      qid: string | undefined;
      value: number | null;
      stddev: number | null;
      bgColor: string | null;
      muxBgClass: string;
    }> = [];

    for (let index = 0; index < displayRows * displayCols; index++) {
      const localRow = Math.floor(index / displayCols);
      const localCol = index % displayCols;
      const actualRow = displayGridStart.row + localRow;
      const actualCol = displayGridStart.col + localCol;

      const muxBox = muxCellMap.get(`${actualRow},${actualCol}`);

      let qid = qidAt.get(`${actualRow},${actualCol}`);
      if (!topologyQubits) {
        if (!qid) {
          const expectedQid = actualRow * gridSize + actualCol;
          if (expectedQid < gridSize * gridSize) qid = String(expectedQid);
        }
      }

      const metric = qid ? displayData[qid] : null;
      const value = metric?.value ?? null;
      const stddev = metric?.stddev ?? null;
      const muxBgClass =
        hasMux && showMuxBoundaries && muxBox
          ? muxBox.isEven
            ? "ring-2 ring-inset ring-primary/20"
            : "ring-2 ring-inset ring-secondary/20"
          : "";
      const bgColor = stats ? getColor(value, stats.min, stats.max) : null;

      cells.push({ index, qid, value, stddev, bgColor, muxBgClass });
    }
    return cells;
  }, [
    displayRows,
    displayCols,
    displayGridStart,
    muxCellMap,
    qidAt,
    topologyQubits,
    displayData,
    gridSize,
    hasMux,
    showMuxBoundaries,
    stats,
    getColor,
  ]);

  // One click handler for every cell; a cell without data opens nothing.
  const handleCellSelect = useCallback(
    (qid: string) => {
      const metric = displayData[qid];
      if (metric) setSelectedQubitInfo({ qid, metric });
    },
    [displayData],
  );

  // Grid content
  const gridContent = useMemo(
    () => (
      <div
        className="grid bg-base-200/50 rounded-[var(--radius-box)] relative"
        style={{
          gap: `${gap}px`,
          padding: `${padding / 2}px`,
          gridTemplateColumns: `repeat(${displayCols}, minmax(${displayCellSize}px, 1fr))`,
          gridTemplateRows: `repeat(${displayRows}, minmax(${displayCellSize}px, 1fr))`,
          width: calculateGridContainerWidth(
            displayCols,
            displayCellSize,
            isMobile,
            viewportHeight,
          ),
        }}
      >
        {gridCellsData.map((cell) => {
          if (!cell.qid) {
            return <EmptyCell key={cell.index} muxBgClass={cell.muxBgClass} />;
          }
          return (
            <GridCell
              key={cell.qid}
              qid={cell.qid}
              value={cell.value}
              stddev={cell.stddev}
              bgColor={cell.bgColor}
              unit={unit}
              muxBgClass={cell.muxBgClass}
              showLabels={showLabels}
              showValues={showValues}
              showUnits={showUnits}
              cellSize={displayCellSize}
              onSelect={handleCellSelect}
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
                gridTemplateColumns: `repeat(${displayCols}, minmax(${displayCellSize}px, 1fr))`,
                gridTemplateRows: `repeat(${displayRows}, minmax(${displayCellSize}px, 1fr))`,
              }}
            >
              {clipMuxBoxes(muxGroups, {
                row: displayGridStart.row,
                col: displayGridStart.col,
                rows: displayRows,
                cols: displayCols,
              }).map((box) => {
                return (
                  <div
                    key={box.muxId}
                    className={muxLabelAreaClass(box)}
                    style={{
                      gridColumn: `${box.col + 1} / span ${box.cols}`,
                      gridRow: `${box.row + 1} / span ${box.rows}`,
                    }}
                  >
                    <div
                      className="font-medium text-base-content/30 bg-base-100/60 px-1 py-px rounded border border-base-content/5"
                      style={{ fontSize: cellFontSize(displayCellSize, 0.13) }}
                    >
                      MUX{box.muxId}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Region selection overlay */}
        {zoomMode === "full" && regionSelectionEnabled && isSquareGrid && viewMode === "region" && (
          <GridTemplateRegionOverlay
            numRegions={numRegions}
            regionSize={regionSize}
            hoveredRegion={hoveredRegion}
            onHoverChange={setHoveredRegion}
            onSelect={zoomToRegion}
            padding={padding}
            gap={gap}
            cols={displayCols}
            rows={displayRows}
            cellSize={displayCellSize}
          />
        )}
      </div>
    ),
    [
      displayCols,
      displayRows,
      displayCellSize,
      isMobile,
      viewportHeight,
      gap,
      padding,
      gridCellsData,
      unit,
      showLabels,
      showValues,
      showUnits,
      handleCellSelect,
      hasMux,
      showMuxBoundaries,
      muxGroups,
      displayGridStart,
      zoomMode,
      regionSelectionEnabled,
      isSquareGrid,
      viewMode,
      numRegions,
      regionSize,
      hoveredRegion,
      setHoveredRegion,
      zoomToRegion,
    ],
  );

  return (
    <div
      className={
        isFullscreen
          ? gridFullscreenPanelClass
          : "flex flex-col h-full space-y-2 max-w-4xl mx-auto w-full mt-8"
      }
    >
      {/* View Mode Toggle */}
      <div className="flex items-center gap-4">
        <GridViewModeSwitch value={viewMode} onValueChange={changeViewMode} />

        <div
          className={
            viewMode !== "region" || zoomMode !== "full" || !isSquareGrid
              ? "invisible pointer-events-none"
              : ""
          }
        >
          <RegionZoomToggle enabled={regionSelectionEnabled} onToggle={setRegionSelectionEnabled} />
        </div>
      </div>

      {/* Back button */}
      {zoomMode === "region" && selectedRegion && (
        <GridRegionBackBar
          region={selectedRegion}
          onBack={showFullGrid}
          detail={
            <>
              {" "}
              (Qubits {displayGridStart.row * gridSize + displayGridStart.col} -{" "}
              {(displayGridStart.row + regionSize - 1) * gridSize +
                displayGridStart.col +
                regionSize -
                1}
              )
            </>
          }
        />
      )}

      {/* Grid display */}
      <GridViewport
        viewMode={viewMode}
        padding={padding}
        isFullscreen={isFullscreen}
        onToggleFullscreen={toggleFullscreen}
        onTransform={handleTransform}
        panClickGuard={panClickGuard}
        viewportRef={containerRef}
      >
        {gridContent}
      </GridViewport>

      {/* Qubit Detail Modal */}
      <Dialog open={isModalOpen} onOpenChange={(open) => !open && setSelectedQubitInfo(null)}>
        <DialogContent
          className="max-sm:top-auto max-sm:bottom-0 max-sm:translate-y-0 max-sm:rounded-b-none w-full p-0 h-[90vh] sm:h-[95vh] !overflow-hidden flex flex-col"
          style={{ maxWidth: "1800px" }}
        >
          {selectedQubitInfo && (
            <>
              <div className="px-4 sm:px-6 py-3 sm:py-4 border-b border-base-300 flex items-center justify-between">
                <div className="min-w-0 flex-1">
                  <DialogTitle className="text-sm font-medium truncate">
                    {selectedQubitInfo.qid} - {title}
                  </DialogTitle>
                  <DialogDescription className="text-sm text-base-content/70 mt-0.5 sm:mt-1">
                    {selectedQubitInfo.metric.value !== null
                      ? `${selectedQubitInfo.metric.value.toFixed(4)}${selectedQubitInfo.metric.stddev != null ? ` ± ${selectedQubitInfo.metric.stddev.toFixed(4)}` : ""} ${unit}`
                      : "No data"}
                  </DialogDescription>
                </div>
                <button
                  type="button"
                  onClick={() => setSelectedQubitInfo(null)}
                  className="btn btn-ghost btn-sm btn-circle flex-shrink-0 ml-2"
                >
                  ✕
                </button>
              </div>
              <div className="flex-1 overflow-auto p-3 sm:p-6">
                <QubitMetricHistoryModal
                  chipId={chipId}
                  qid={selectedQubitInfo.qid}
                  metricName={metricKey}
                  metricUnit={unit}
                  metricScale={scale}
                  startAt={startAt}
                  endAt={endAt}
                />
              </div>
              <div className="px-4 sm:px-6 py-3 sm:py-4 border-t border-base-300 flex justify-between items-center">
                <LineageButton
                  target={{
                    parameterName: metricKey,
                    qid: selectedQubitInfo.qid,
                    chipId,
                  }}
                  className="btn btn-ghost btn-sm sm:btn-md"
                >
                  <GitBranch data-icon="inline-start" />
                  <span className="hidden sm:inline">Lineage</span>
                </LineageButton>
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() => setSelectedQubitInfo(null)}
                    className="btn btn-ghost btn-sm sm:btn-md"
                  >
                    Close
                  </button>
                  <a
                    href={`/chip/${chipId}/qubit/${selectedQubitInfo.qid}`}
                    className="btn btn-primary btn-sm sm:btn-md"
                  >
                    Details
                  </a>
                </div>
              </div>
            </>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
