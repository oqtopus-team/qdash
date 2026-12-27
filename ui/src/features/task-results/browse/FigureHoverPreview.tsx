import { type CSSProperties, useCallback, useLayoutEffect, useState } from "react";
import { createPortal } from "react-dom";

import { QubitTile } from "@/components/ui/QubitTile";
import { FigureImage } from "@/features/task-results/browse/FigureImage";
import type { FigurePreviewTarget } from "@/features/task-results/browse/FigureThumbnailStrip";
import { useFigurePreviewUrl } from "@/features/task-results/browse/useFigurePreviewUrl";
import { useEscapeLayer } from "@/hooks/useFullscreenPanel";
import type { TaskResultListItem } from "@/schemas";

const MAX_WIDTH = 520;
const MAX_HEIGHT = 440;
const GAP = 8;

interface Box {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** A box beside `anchor`, below it when there is room and always inside the viewport. */
export function placePreview(
  anchor: Pick<DOMRect, "left" | "top" | "bottom" | "width">,
  viewport: { width: number; height: number },
): Box {
  const width = Math.max(0, Math.min(MAX_WIDTH, viewport.width - 2 * GAP));
  const height = Math.max(0, Math.min(MAX_HEIGHT, viewport.height - 2 * GAP));
  const clamp = (value: number, max: number) => Math.max(GAP, Math.min(value, max));
  const below = anchor.bottom + GAP;
  const above = anchor.top - GAP - height;
  const fitsBelow = below + height + GAP <= viewport.height;
  return {
    left: clamp(anchor.left + anchor.width / 2 - width / 2, viewport.width - width - GAP),
    top: clamp(fitsBelow || above < GAP ? below : above, viewport.height - height - GAP),
    width,
    height,
  };
}

interface FigureHoverPreviewProps extends Omit<FigurePreviewTarget, "taskId"> {
  /** The result as the list has it now. */
  item: TaskResultListItem;
  scopeKey: string;
  onDismiss: () => void;
}

/**
 * The enlarged figure of the thumbnail under the pointer or the focus, over the page so nothing
 * moves. The thumbnail stands in until the larger image arrives; both come from the figure cache.
 */
export function FigureHoverPreview({
  item,
  figureIndex,
  anchor,
  scopeKey,
  onDismiss,
}: FigureHoverPreviewProps) {
  const figure = { scopeKey, item, figureIndex };
  const enlarged = useFigurePreviewUrl({ ...figure, variant: "preview" });
  const thumbnail = useFigurePreviewUrl({ ...figure, variant: "thumbnail" });
  const shown = enlarged.status !== "ready" && thumbnail.status === "ready" ? thumbnail : enlarged;
  const [box, setBox] = useState<Box | null>(null);

  useEscapeLayer(true, onDismiss);

  const place = useCallback(() => {
    if (!anchor.isConnected) {
      onDismiss();
      return;
    }
    setBox(
      placePreview(anchor.getBoundingClientRect(), {
        width: window.innerWidth,
        height: window.innerHeight,
      }),
    );
  }, [anchor, onDismiss]);

  useLayoutEffect(() => {
    place();
    // Focusing a thumbnail partly out of view scrolls it in; follow it instead of closing.
    window.addEventListener("scroll", place, { capture: true, passive: true });
    window.addEventListener("resize", place);
    return () => {
      window.removeEventListener("scroll", place, { capture: true });
      window.removeEventListener("resize", place);
    };
  }, [place]);

  const style: CSSProperties = box ?? { visibility: "hidden" };
  return createPortal(
    <div
      role="tooltip"
      data-testid="figure-hover-preview"
      style={style}
      className="pointer-events-none fixed z-[65] flex flex-col overflow-hidden rounded-box border border-base-300 bg-base-100 shadow-xl"
    >
      <div className="flex items-center gap-2 border-b border-base-300 px-3 py-2 text-xs">
        <span className="min-w-0 truncate font-medium">{item.task_name || "Unnamed"}</span>
        {item.qid && <QubitTile qid={item.qid} />}
        <span className="min-w-0 truncate font-mono text-base-content/70">{item.execution_id}</span>
        <span className="ml-auto shrink-0 font-mono text-base-content/70">
          {figureIndex + 1} / {item.figure_count ?? 0}
        </span>
      </div>
      <div className="min-h-0 flex-1 p-2">
        <FigureImage
          figure={shown}
          alt={`Figure ${figureIndex + 1} of ${item.task_name || "unnamed"}`}
          showReason
        />
      </div>
    </div>,
    document.body,
  );
}
