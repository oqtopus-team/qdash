import { useCallback, useEffect, useLayoutEffect, useMemo, useState, type RefObject } from "react";

import {
  fitGridToViewport,
  zoomAtPoint,
  type ViewTransform,
  type ViewportSize,
} from "./chipCanvasMath";

export const CELL_WORLD_SIZE = 60;
export const GAP_WORLD_SIZE = 6;
export const FIT_PADDING_PX = 24;
/** The largest a cell may get on screen: enough to read a figure's axis labels and fit. */
const MAX_CELL_PX = 400;
// happy-dom and a not-yet-laid-out container report no size; draw at a sensible default.
const FALLBACK_VIEWPORT: ViewportSize = { width: 800, height: 560 };

/**
 * Pan/zoom state of a chip canvas: the measured viewport, the current transform, and the
 * wheel zoom. Until the user moves the view (or after the grid changes shape) the grid is
 * fitted to the viewport and follows resizes.
 */
export function useChipCanvasCamera(
  wrapperRef: RefObject<HTMLDivElement | null>,
  rows: number,
  cols: number,
  remeasureKey: unknown,
) {
  const [measured, setMeasured] = useState<ViewportSize>({ width: 0, height: 0 });
  const viewport = measured.width > 0 && measured.height > 0 ? measured : FALLBACK_VIEWPORT;

  const gridKey = `${rows}x${cols}`;
  const [view, setView] = useState<{ key: string; transform: ViewTransform } | null>(null);
  const fitTransform = useMemo(
    () =>
      fitGridToViewport(
        rows,
        cols,
        viewport.width,
        viewport.height,
        CELL_WORLD_SIZE,
        GAP_WORLD_SIZE,
        FIT_PADDING_PX,
      ),
    [rows, cols, viewport.width, viewport.height],
  );
  const transform = view?.key === gridKey ? view.transform : fitTransform;
  const minScale = fitTransform.scale * 0.5;
  const maxScale = Math.max(fitTransform.scale, MAX_CELL_PX / CELL_WORLD_SIZE);

  const updateTransform = useCallback(
    (next: (current: ViewTransform) => ViewTransform) => {
      setView((prev) => ({
        key: gridKey,
        transform: next(prev?.key === gridKey ? prev.transform : fitTransform),
      }));
    },
    [gridKey, fitTransform],
  );
  const setTransform = useCallback(
    (next: ViewTransform) => setView({ key: gridKey, transform: next }),
    [gridKey],
  );
  const fit = useCallback(() => setView(null), []);
  const zoomBy = useCallback(
    (factor: number) =>
      updateTransform((current) =>
        zoomAtPoint(current, factor, viewport.width / 2, viewport.height / 2, minScale, maxScale),
      ),
    [updateTransform, viewport.width, viewport.height, minScale, maxScale],
  );

  useLayoutEffect(() => {
    const wrapper = wrapperRef.current;
    if (!wrapper) return;
    const measure = () =>
      setMeasured((prev) =>
        prev.width === wrapper.clientWidth && prev.height === wrapper.clientHeight
          ? prev
          : { width: wrapper.clientWidth, height: wrapper.clientHeight },
      );
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(wrapper);
    return () => observer.disconnect();
  }, [wrapperRef, remeasureKey]);

  // React's wheel listener is passive; zooming must cancel the page scroll.
  useEffect(() => {
    const wrapper = wrapperRef.current;
    if (!wrapper) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const bounds = wrapper.getBoundingClientRect();
      const lines = event.deltaMode === 1 ? 16 : 1;
      // A trackpad pinch arrives as ctrl+wheel with small deltas.
      const sensitivity = event.ctrlKey ? 0.01 : 0.0015;
      const factor = Math.exp(-event.deltaY * lines * sensitivity);
      updateTransform((current) =>
        zoomAtPoint(
          current,
          factor,
          event.clientX - bounds.left,
          event.clientY - bounds.top,
          minScale,
          maxScale,
        ),
      );
    };
    wrapper.addEventListener("wheel", onWheel, { passive: false });
    return () => wrapper.removeEventListener("wheel", onWheel);
  }, [wrapperRef, updateTransform, minScale, maxScale]);

  return {
    viewport,
    transform,
    minScale,
    maxScale,
    updateTransform,
    setTransform,
    fit,
    zoomBy,
  };
}
