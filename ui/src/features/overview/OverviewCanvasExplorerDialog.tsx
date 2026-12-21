import { useRef, useState, type RefObject } from "react";

import { X } from "lucide-react";

import type { ChipCanvasItem } from "@/components/canvas/chipCanvasMath";
import {
  ChipCanvasViewport,
  type ChipCanvasFrame,
  type ChipCanvasJumpTarget,
} from "@/components/canvas/ChipCanvasViewport";
import type { CanvasThemeColors } from "@/components/canvas/useCanvasThemeColors";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";

import { MetricNoteSummary, type MetricNoteTooltipContent } from "./MetricNoteTooltip";

/** What an Overview canvas hands its explorer: the same drawing, items, and lookups. */
export interface OverviewExplorerSource {
  rows: number;
  cols: number;
  draw: (frame: ChipCanvasFrame) => void;
  items: readonly ChipCanvasItem[];
  tooltipFor: (id: string) => MetricNoteTooltipContent;
  describe: (id: string) => string;
  search: (query: string) => ChipCanvasJumpTarget | null;
  searchLabel: string;
  searchPlaceholder: string;
  getMinimapCellFill?: (row: number, col: number, colors: CanvasThemeColors) => string | null;
  getMinimapItemFill?: (id: string, colors: CanvasThemeColors) => string | null;
}

interface OverviewCanvasExplorerDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  source: OverviewExplorerSource;
  /** Opens the target's note editor; called after the dialog has closed. */
  onActivate?: (id: string) => void;
  /** Label of the button that activates the selected target. */
  activateLabel: string;
  /** Receives focus when the dialog closes, normally the button that opened it. */
  returnFocusRef: RefObject<HTMLElement | null>;
}

/**
 * Zoomable explorer of one Overview heatmap: the pan/zoom chip canvas with minimap and jump-to
 * search in a dialog. A click selects a target and shows its notes beside the canvas; Enter,
 * Space, or the panel's button activates it, which closes the dialog first so the note editor
 * that opens next does not stack a second focus trap on this one.
 */
export function OverviewCanvasExplorerDialog({
  open,
  onOpenChange,
  title,
  source,
  onActivate,
  activateLabel,
  returnFocusRef,
}: OverviewCanvasExplorerDialogProps) {
  const pendingRef = useRef<string | null>(null);
  const commit = (id: string) => {
    pendingRef.current = id;
    onOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="max-w-6xl p-4 sm:p-6"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          returnFocusRef.current?.focus();
          const id = pendingRef.current;
          pendingRef.current = null;
          if (id !== null) onActivate?.(id);
        }}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <DialogTitle className="truncate">{title}</DialogTitle>
            <DialogDescription className="mt-0.5 text-sm text-base-content/60">
              Drag to pan, scroll or pinch to zoom, and search for a qubit, coupling, or MUX.
            </DialogDescription>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm btn-square shrink-0"
            aria-label="Close explorer"
            onClick={() => onOpenChange(false)}
          >
            <X className="size-4" aria-hidden="true" />
          </button>
        </div>
        <ExplorerViewport
          title={title}
          source={source}
          onCommit={onActivate ? commit : undefined}
          activateLabel={activateLabel}
        />
      </DialogContent>
    </Dialog>
  );
}

interface ExplorerViewportProps {
  title: string;
  source: OverviewExplorerSource;
  onCommit?: (id: string) => void;
  activateLabel: string;
}

/** The viewport and selection panel; mounted only while the dialog is open, so each opening starts fresh. */
function ExplorerViewport({ title, source, onCommit, activateLabel }: ExplorerViewportProps) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected =
    selectedId !== null && source.items.some((item) => item.id === selectedId) ? selectedId : null;

  return (
    <ChipCanvasViewport
      rows={source.rows}
      cols={source.cols}
      ariaLabel={`${title} explorer`}
      draw={source.draw}
      items={source.items}
      selectedId={selected}
      onSelectedIdChange={setSelectedId}
      onItemActivate={(id, trigger) => {
        // A click selects (so a double click can zoom); the keyboard activates.
        if (trigger === "pointer" || !onCommit) return false;
        onCommit(id);
        return true;
      }}
      getMinimapCellFill={source.getMinimapCellFill}
      getMinimapItemFill={source.getMinimapItemFill}
      renderTooltip={(id) => source.tooltipFor(id).header}
      describeItem={source.describe}
      onSearch={source.search}
      searchLabel={source.searchLabel}
      searchPlaceholder={source.searchPlaceholder}
      allowFullscreen={false}
      aside={
        <section
          aria-label="Selected target"
          className="space-y-3 rounded-box border border-base-300 bg-base-100 p-3 text-xs"
        >
          {selected !== null ? (
            <>
              <div className="space-y-2">
                <MetricNoteSummary content={source.tooltipFor(selected)} />
              </div>
              {onCommit && (
                <button
                  type="button"
                  className="btn btn-primary btn-sm w-full"
                  onClick={() => onCommit(selected)}
                >
                  {activateLabel}
                </button>
              )}
            </>
          ) : (
            <p className="text-base-content/60">
              Select a target to see its value and notes.
              {onCommit ? " Press Enter on a selected target to open it." : ""}
            </p>
          )}
        </section>
      }
    />
  );
}
