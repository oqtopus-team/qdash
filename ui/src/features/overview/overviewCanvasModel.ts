import { useMemo } from "react";

import {
  couplingPairKey,
  pairsFromCouplingIds,
  placeCouplings,
  resolveChipCanvasSearch,
  type CanvasCoupling,
} from "@/components/canvas/chipCanvasCouplings";
import type { ChipCanvasItem } from "@/components/canvas/chipCanvasMath";
import type { ChipCanvasJumpTarget } from "@/components/canvas/ChipCanvasViewport";
import { useChipCanvasLayout } from "@/hooks/useChipCanvasLayout";
import { getValueExtent, pickColor, type ColorRange } from "@/lib/utils/color-scale";
import type { MuxGroupBox } from "@/lib/utils/mux-groups";

import type { ForumLabelDefinition } from "../forum/categories";
import { getForumMarkerStyle } from "../forum/ForumLabelBadge";
import type { CouplingMetricGridProps } from "./CouplingMetricGrid";
import type { MetricNoteTooltipContent } from "./MetricNoteTooltip";
import type { QubitMetricGridProps } from "./QubitMetricGrid";

/** The DOM grids' default square chip when the topology gives no size. */
const DEFAULT_GRID_SIZE = 8;
/** Coupling badge of the metric heatmap, as a fraction of a cell (the DOM chip is 72% x 50%). */
const METRIC_BADGE_HALF_ALONG = 0.36;
const METRIC_BADGE_HALF_ACROSS = 0.25;
/** Summary bars are thin; their hit box is wider than the bar so they stay easy to point at. */
export const SUMMARY_BAR_HALF_ALONG = 0.37;
const SUMMARY_BAR_HALF_ACROSS = 0.14;
const NO_QIDS: string[] = [];

/** Annotation markers of one target, the same ones the DOM grids show. */
export interface OverviewCanvasMarkers {
  /** Top-right note marker: this metric's note or a pinned summary, or a note on another metric. */
  note: "note" | "cross" | null;
  hasTargetNote: boolean;
  hasForumDiscussion: boolean;
  /** Fill of the forum marker; null falls back to the info color. */
  forumColor: string | null;
}

interface OverviewQubitCell extends OverviewCanvasMarkers {
  qid: string;
  value: number | null;
  fill: string | null;
}

interface OverviewCouplingBadge extends CanvasCoupling, OverviewCanvasMarkers {
  value: number | null;
  fill: string | null;
  /** Cell offset from source to target qubit, giving the coupling's true slope. */
  dirX: number;
  dirY: number;
}

interface OverviewCanvasModelBase {
  rows: number;
  cols: number;
  items: ChipCanvasItem[];
  muxGroups: MuxGroupBox[];
  showMux: boolean;
  summary: boolean;
  tooltipFor: (id: string) => MetricNoteTooltipContent;
  /** Accessible description of a target, as the DOM grids' cell labels read. */
  describe: (id: string) => string;
  search: (query: string) => ChipCanvasJumpTarget | null;
}

export interface OverviewQubitModel extends OverviewCanvasModelBase {
  /** Row-major cells; undefined where no qubit sits. */
  cells: (OverviewQubitCell | undefined)[];
}

export interface OverviewCouplingModel extends OverviewCanvasModelBase {
  qidAt: (string | undefined)[];
  couplings: OverviewCouplingBadge[];
  couplingById: Map<string, OverviewCouplingBadge>;
}

interface AnnotationSources {
  noted?: Set<string>;
  targetNoted?: Set<string>;
  crossMetricNoted?: Set<string>;
  forumLinked?: Record<string, string | null>;
  forumLabels?: ForumLabelDefinition[];
}

function markersFor(id: string, sources: AnnotationSources): OverviewCanvasMarkers {
  const hasNote = sources.noted?.has(id) ?? false;
  const hasTargetNote = sources.targetNoted?.has(id) ?? false;
  const forumLabel = sources.forumLinked?.[id];
  const hasCrossMetricNote =
    !hasNote && !hasTargetNote && (sources.crossMetricNoted?.has(id) ?? false);
  return {
    note: hasNote || hasTargetNote ? "note" : hasCrossMetricNote ? "cross" : null,
    hasTargetNote,
    hasForumDiscussion: forumLabel !== undefined,
    forumColor:
      forumLabel === undefined
        ? null
        : (getForumMarkerStyle(forumLabel, sources.forumLabels)?.backgroundColor ?? null),
  };
}

/** The suffix the DOM grids append to a cell's label for its notes and discussions. */
function annotationSuffix(markers: OverviewCanvasMarkers, noted: boolean): string {
  return (
    (noted
      ? " · has legacy metric note"
      : markers.hasTargetNote
        ? " · has pinned summary"
        : markers.note === "cross"
          ? " · legacy note on another metric"
          : "") + (markers.hasForumDiscussion ? " · has linked forum discussion" : "")
  );
}

function resolveRange(
  metricData: QubitMetricGridProps["metricData"],
  colorRange: ColorRange | null | undefined,
): ColorRange {
  if (colorRange) return colorRange;
  if (!metricData) return { min: 0, max: 0 };
  return getValueExtent(Object.values(metricData).map((m) => m.value)) ?? { min: 0, max: 0 };
}

function tooltipContent(
  id: string,
  header: string,
  notesByTarget: QubitMetricGridProps["notesByTarget"],
  targetNotesByTarget: QubitMetricGridProps["targetNotesByTarget"],
  forumLinksByTarget: QubitMetricGridProps["forumLinksByTarget"],
  metricKey: string | undefined,
): MetricNoteTooltipContent {
  const allNotes = notesByTarget?.[id] ?? [];
  return {
    header,
    targetNote: targetNotesByTarget?.[id],
    current: allNotes.find((n) => n.metricKey === metricKey),
    others: allNotes.filter((n) => n.metricKey !== metricKey),
    forumLinks: forumLinksByTarget?.[id] ?? [],
  };
}

/** Qubit cells, markers, and lookups of the Overview qubit canvas, laid out as `QubitMetricGrid`. */
export function useOverviewQubitModel({
  metricData,
  unit,
  topologyId,
  colors,
  colorRange,
  notedQids,
  targetNotedQids,
  forumLinkedQids,
  forumLabels,
  forumLinksByTarget,
  crossMetricNotedQids,
  notesByTarget,
  targetNotesByTarget,
  metricKey,
  presentation = "metric",
}: QubitMetricGridProps): OverviewQubitModel {
  const layout = useChipCanvasLayout(topologyId, DEFAULT_GRID_SIZE, NO_QIDS);
  const summary = presentation === "summary";

  return useMemo(() => {
    const { rows, cols, qidAt, cellOf, muxGroups, showMux } = layout;
    const { min, max } = resolveRange(metricData, colorRange);
    const sources: AnnotationSources = {
      noted: notedQids,
      targetNoted: targetNotedQids,
      crossMetricNoted: crossMetricNotedQids,
      forumLinked: forumLinkedQids,
      forumLabels,
    };
    const items: ChipCanvasItem[] = [];
    const cellById = new Map<string, OverviewQubitCell>();
    const cells = qidAt.map((qid, index) => {
      if (qid === undefined) return undefined;
      const value = metricData?.[qid]?.value ?? null;
      const cell: OverviewQubitCell = {
        qid,
        value,
        fill: value !== null ? pickColor(value, min, max, colors) : null,
        ...markersFor(qid, sources),
      };
      cellById.set(qid, cell);
      items.push({
        id: qid,
        row: Math.floor(index / cols),
        col: index % cols,
        halfWidth: 0.5,
        halfHeight: 0.5,
      });
      return cell;
    });

    const valueText = (qid: string, separator: string) => {
      const value = cellById.get(qid)?.value ?? null;
      return value !== null
        ? `${separator}${qid}: ${value.toFixed(4)} ${unit}`
        : `${separator}${qid}: No data`;
    };

    return {
      rows,
      cols,
      cells,
      items,
      muxGroups,
      showMux,
      summary,
      tooltipFor: (qid) =>
        tooltipContent(
          qid,
          valueText(qid, "Q"),
          notesByTarget,
          targetNotesByTarget,
          forumLinksByTarget,
          metricKey,
        ),
      describe: (qid) => {
        const cell = cellById.get(qid);
        if (!cell) return qid;
        const base = summary ? `Q${qid}: pinned summary target` : valueText(qid, "Q");
        return base + annotationSuffix(cell, notedQids?.has(qid) ?? false);
      },
      search: (query) =>
        resolveChipCanvasSearch(query, {
          muxGroups,
          qubitItem: (qid) => (cellById.has(String(qid)) ? String(qid) : null),
          qubitCell: (qid) => cellOf(qid),
          muxSelection: (box) => {
            const members = box.qids.filter((qid) => cellById.has(String(qid)));
            return members.length === 1 ? String(members[0]) : null;
          },
        }),
    };
  }, [
    layout,
    metricData,
    colorRange,
    colors,
    unit,
    summary,
    notedQids,
    targetNotedQids,
    crossMetricNotedQids,
    forumLinkedQids,
    forumLabels,
    forumLinksByTarget,
    notesByTarget,
    targetNotesByTarget,
    metricKey,
  ]);
}

/** Coupling badges, markers, and lookups of the Overview coupling canvas, as `CouplingMetricGrid`. */
export function useOverviewCouplingModel({
  metricData,
  unit,
  topologyId,
  colors,
  colorRange,
  reverseDirection = false,
  notedTargets,
  targetNotedTargets,
  forumLinkedTargets,
  forumLabels,
  forumLinksByTarget,
  crossMetricNotedTargets,
  notesByTarget,
  targetNotesByTarget,
  metricKey,
  presentation = "metric",
}: CouplingMetricGridProps): OverviewCouplingModel {
  const layout = useChipCanvasLayout(topologyId, DEFAULT_GRID_SIZE, NO_QIDS);
  const summary = presentation === "summary";

  return useMemo(() => {
    const { rows, cols, qidAt, positionOf, cellOf, muxGroups, showMux, topologyCouplings } = layout;
    const { min, max } = resolveRange(metricData, colorRange);
    const sources: AnnotationSources = {
      noted: notedTargets,
      targetNoted: targetNotedTargets,
      crossMetricNoted: crossMetricNotedTargets,
      forumLinked: forumLinkedTargets,
      forumLabels,
    };
    // Without topology couplings, "0-1" and "1-0" in the data are one coupling: keep a single
    // forward pair per qubit pair, so one badge is drawn, hit, and searched, and the direction
    // toggle flips it.
    const pairs = topologyCouplings ?? pairsFromCouplingIds(Object.keys(metricData ?? {}));

    const couplings: OverviewCouplingBadge[] = [];
    const items: ChipCanvasItem[] = [];
    const couplingById = new Map<string, OverviewCouplingBadge>();
    const idByPair = new Map<string, string>();
    for (const placed of placeCouplings(pairs, reverseDirection, positionOf)) {
      const pairKey = couplingPairKey(placed.source, placed.target);
      if (idByPair.has(pairKey)) continue;
      const from = positionOf(placed.source);
      const to = positionOf(placed.target);
      if (!from || !to) continue;
      const value = metricData?.[placed.id]?.value ?? null;
      const dirX = to.col - from.col;
      const dirY = to.row - from.row;
      const badge: OverviewCouplingBadge = {
        ...placed,
        value,
        fill: value !== null ? pickColor(value, min, max, colors) : null,
        dirX,
        dirY,
        ...markersFor(placed.id, sources),
      };
      // Summary bars lie along the coupling; metric badges stay upright, as on the DOM grid.
      // A rotated bar is hit inside its axis-aligned bounding box.
      const angle = summary ? Math.atan2(dirY, dirX) : 0;
      const along = summary ? SUMMARY_BAR_HALF_ALONG : METRIC_BADGE_HALF_ALONG;
      const across = summary ? SUMMARY_BAR_HALF_ACROSS : METRIC_BADGE_HALF_ACROSS;
      const cos = Math.abs(Math.cos(angle));
      const sin = Math.abs(Math.sin(angle));
      couplings.push(badge);
      couplingById.set(placed.id, badge);
      idByPair.set(pairKey, placed.id);
      items.push({
        id: placed.id,
        row: placed.row,
        col: placed.col,
        halfWidth: along * cos + across * sin,
        halfHeight: along * sin + across * cos,
      });
    }

    const valueText = (id: string, arrow: string) => {
      const badge = couplingById.get(id);
      const [source, target] = id.split("-");
      const name = `Q${source}${arrow}Q${target}`;
      const value = badge?.value ?? null;
      return value !== null ? `${name}: ${value.toFixed(4)} ${unit}` : `${name}: No data`;
    };

    return {
      rows,
      cols,
      qidAt,
      couplings,
      couplingById,
      items,
      muxGroups,
      showMux,
      summary,
      tooltipFor: (id) =>
        tooltipContent(
          id,
          valueText(id, " → "),
          notesByTarget,
          targetNotesByTarget,
          forumLinksByTarget,
          metricKey,
        ),
      describe: (id) => {
        const badge = couplingById.get(id);
        if (!badge) return id;
        const [source, target] = id.split("-");
        const base = summary ? `Q${source}→Q${target}: pinned summary target` : valueText(id, "→");
        return base + annotationSuffix(badge, notedTargets?.has(id) ?? false);
      },
      search: (query) =>
        resolveChipCanvasSearch(query, {
          muxGroups,
          qubitCell: (qid) => cellOf(qid),
          couplingItem: (a, b) => idByPair.get(couplingPairKey(a, b)) ?? null,
        }),
    };
  }, [
    layout,
    metricData,
    colorRange,
    colors,
    unit,
    summary,
    reverseDirection,
    notedTargets,
    targetNotedTargets,
    crossMetricNotedTargets,
    forumLinkedTargets,
    forumLabels,
    forumLinksByTarget,
    notesByTarget,
    targetNotesByTarget,
    metricKey,
  ]);
}
