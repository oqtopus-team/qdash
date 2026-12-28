import { memo, useMemo, useRef } from "react";

import { MessageSquare } from "lucide-react";

import { useTopologyConfig } from "@/hooks/useTopologyConfig";
import type { ForumLabelDefinition } from "../forum/categories";
import { getForumMarkerStyle } from "../forum/ForumLabelBadge";
import { type ColorRange, getValueExtent, pickColor } from "@/lib/utils/color-scale";
import { getQubitGridPosition, type TopologyLayoutParams } from "@/lib/utils/grid-position";

import {
  MetricTooltipLayer,
  type ForumLinkEntry,
  type MetricTooltipContent,
} from "./MetricTooltip";

interface MetricValue {
  value: number | null;
  stddev?: number | null;
}

export interface QubitMetricGridProps {
  metricData: { [key: string]: MetricValue } | null;
  unit: string;
  topologyId: string;
  colors: string[];
  /**
   * Interval mapped onto `colors`. Defaults to the extent of `metricData`;
   * values outside it take the end colors.
   */
  colorRange?: ColorRange | null;
  /** Maximum cell side length in px. Cells shrink to fit narrower containers. */
  maxCellSize?: number;
  /** Linked forum discussion label keyed by qubit ID. */
  forumLinkedQids?: Record<string, string | null>;
  /** Forum label definitions used to resolve marker colors. */
  forumLabels?: ForumLabelDefinition[];
  /** Linked forum discussion details keyed by qubit ID. */
  forumLinksByTarget?: Record<string, ForumLinkEntry[]>;
  /** Presentation optimized for metric heatmaps or the forum topic topology. */
  presentation?: "metric" | "summary";
  /** Click handler when a qubit cell is clicked. */
  onQubitClick?: (qid: string) => void;
}

/**
 * Read-only, fixed-size qubit heatmap for the Overview page and dashboard panels.
 * Skips zoom/pan/region controls so multiple instances can be stacked on a single page. Cells are
 * clickable and show a marker when a forum topic is linked.
 */
export const QubitMetricGrid = memo(function QubitMetricGrid({
  metricData,
  unit,
  topologyId,
  colors,
  colorRange,
  maxCellSize = 60,
  forumLinkedQids,
  forumLabels,
  forumLinksByTarget,
  presentation = "metric",
  onQubitClick,
}: QubitMetricGridProps) {
  const isSummaryPresentation = presentation === "summary";
  const {
    muxSize = 2,
    hasMux = false,
    layoutType = "grid",
    qubits: topologyQubits,
    gridSize: topologyGridSize,
  } = useTopologyConfig(topologyId) ?? {};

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
    const size = topologyGridSize ?? 8;
    return { gridRows: size, gridCols: size };
  }, [topologyQubits, topologyGridSize]);

  const layoutParams: TopologyLayoutParams = useMemo(
    () => ({
      muxEnabled: hasMux,
      muxSize,
      gridSize: Math.max(gridRows, gridCols),
      layoutType,
    }),
    [hasMux, muxSize, gridRows, gridCols, layoutType],
  );

  const { min: rangeMin, max: rangeMax } = useMemo<ColorRange>(() => {
    if (colorRange) return colorRange;
    if (!metricData) return { min: 0, max: 0 };
    return (
      getValueExtent(Object.values(metricData).map((m) => m.value)) ?? {
        min: 0,
        max: 0,
      }
    );
  }, [metricData, colorRange]);

  // Map (row,col) -> qid using topology when available, else getQubitGridPosition
  const cellMap = useMemo(() => {
    const map = new Map<string, string>();
    if (topologyQubits) {
      Object.entries(topologyQubits).forEach(([qid, pos]) => {
        map.set(`${pos.row}-${pos.col}`, qid);
      });
      return map;
    }
    for (let i = 0; i < gridRows * gridCols; i++) {
      const { row, col } = getQubitGridPosition(i, layoutParams);
      map.set(`${row}-${col}`, String(i));
    }
    return map;
  }, [topologyQubits, gridRows, gridCols, layoutParams]);

  const cells = useMemo(() => {
    const list: Array<{ row: number; col: number; qid?: string }> = [];
    for (let r = 0; r < gridRows; r++) {
      for (let c = 0; c < gridCols; c++) {
        list.push({ row: r, col: c, qid: cellMap.get(`${r}-${c}`) });
      }
    }
    return list;
  }, [gridRows, gridCols, cellMap]);

  const gridRef = useRef<HTMLDivElement>(null);
  const tooltipFor = (qid: string): MetricTooltipContent => {
    const value = metricData?.[qid]?.value ?? null;
    return {
      header: value !== null ? `Q${qid}: ${value.toFixed(4)} ${unit}` : `Q${qid}: No data`,
      forumLinks: forumLinksByTarget?.[qid] ?? [],
    };
  };

  return (
    <div
      ref={gridRef}
      className="grid gap-0.5 mx-auto w-full"
      style={{
        gridTemplateColumns: `repeat(${gridCols}, minmax(0, 1fr))`,
        maxWidth: `${gridCols * maxCellSize + (gridCols - 1) * 2}px`,
      }}
    >
      {cells.map(({ row, col, qid }) => {
        if (qid === undefined) {
          return (
            <div
              key={`${row}-${col}`}
              className={`rounded-md aspect-square ${
                isSummaryPresentation
                  ? "bg-base-200/40 border border-base-300/50"
                  : "bg-base-300/30"
              }`}
            />
          );
        }
        const metric = metricData?.[qid];
        const value = metric?.value ?? null;
        const bg = value !== null ? pickColor(value, rangeMin, rangeMax, colors) : null;
        const forumLabel = forumLinkedQids?.[qid];
        const hasForumDiscussion = forumLabel !== undefined;
        const forumMarkerStyle = getForumMarkerStyle(forumLabel, forumLabels);
        const handleClick = () => onQubitClick?.(qid);
        const summaryTileClass = hasForumDiscussion
          ? "bg-info/10 border-info/40 text-base-content"
          : "bg-base-100 border-base-300 text-base-content";
        const titleText =
          (isSummaryPresentation
            ? `Q${qid}`
            : value !== null
              ? `${qid}: ${value.toFixed(4)} ${unit}`
              : `${qid}: No data`) +
          (hasForumDiscussion ? " · has linked forum discussion" : "") +
          (onQubitClick
            ? isSummaryPresentation
              ? " (click to view forum discussions)"
              : " (click to inspect metric)"
            : "");
        const Tag = onQubitClick ? "button" : "div";
        return (
          <Tag
            key={`${row}-${col}`}
            data-tooltip-target={qid}
            onClick={onQubitClick ? handleClick : undefined}
            className={`aspect-square rounded-md flex flex-col items-center justify-center relative shadow-sm text-left transition-colors ${
              isSummaryPresentation ? `border ${summaryTileClass}` : ""
            } ${onQubitClick ? "cursor-pointer hover:ring-2 hover:ring-primary/60" : ""}`}
            style={{
              backgroundColor: isSummaryPresentation ? undefined : (bg ?? undefined),
            }}
            aria-label={titleText}
          >
            <span
              className={
                isSummaryPresentation
                  ? "text-sm font-medium leading-none"
                  : `absolute top-0.5 left-0.5 text-xs font-medium px-1 rounded leading-tight ${
                      bg ? "bg-black/30 text-white" : "bg-base-200 text-base-content"
                    }`
              }
            >
              {isSummaryPresentation ? `Q${qid}` : qid}
            </span>
            {hasForumDiscussion && (
              <span
                className="absolute bottom-1 right-1 rounded-full p-0.5 shadow"
                style={forumMarkerStyle}
                title="Linked forum discussion"
              >
                <MessageSquare className="h-3 w-3" />
              </span>
            )}
            {!isSummaryPresentation &&
              (value !== null ? (
                <span className="text-xs font-medium text-white drop-shadow leading-tight mt-1.5">
                  {value.toFixed(2)}
                </span>
              ) : (
                <span className="text-xs text-base-content/40 mt-1.5">N/A</span>
              ))}
          </Tag>
        );
      })}
      <MetricTooltipLayer containerRef={gridRef} getContent={tooltipFor} />
    </div>
  );
});
