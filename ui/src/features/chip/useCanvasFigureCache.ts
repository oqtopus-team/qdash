import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { executionFigureUrl } from "@/lib/utils/executionFiles";

/** Figures kept decoded at once; a 64-qubit chip with its couplings fits several times over. */
const DEFAULT_MAX_ENTRIES = 512;

export interface CanvasFigureCache {
  /** Start a drawn frame. Figures requested in the current frame are never evicted. */
  beginFrame: () => void;
  /**
   * The loaded figure image of a stored figure path, or null while it loads, after it
   * failed, or when the cache is full of figures this frame already uses. The first call for
   * a path starts its load, so call it only for cells on screen.
   */
  getImage: (path: string) => HTMLImageElement | null;
  /** Bumped once per animation frame in which figures finished loading. */
  revision: number;
}

interface CacheEntry {
  image: HTMLImageElement;
  /** The frame that last requested this figure. */
  frame: number;
}

function isDrawable(image: HTMLImageElement): boolean {
  return image.complete && image.naturalWidth > 0 && image.naturalHeight > 0;
}

function detach(image: HTMLImageElement): void {
  image.onload = null;
  image.onerror = null;
}

/**
 * Figure images for a canvas, loaded on demand and kept in a bounded least-recently-used
 * cache. Call `beginFrame()` before each draw: when the cache is full, only figures no
 * longer on screen are evicted, so more visible figures than the cache holds draw the
 * overflow as status tiles instead of evicting and reloading each other every frame. Loads
 * that finish in the same animation frame cause one `revision` bump. Paths that fail are
 * not retried until the component remounts.
 *
 * The returned object changes identity with `revision`, so a draw callback that depends on
 * it redraws as figures arrive.
 */
export function useCanvasFigureCache(maxEntries = DEFAULT_MAX_ENTRIES): CanvasFigureCache {
  const [revision, setRevision] = useState(0);
  // Map insertion order is the recency order: a hit moves its entry to the end.
  const entriesRef = useRef(new Map<string, CacheEntry>());
  const failedPathsRef = useRef(new Set<string>());
  const frameRef = useRef(0);
  const redrawRef = useRef<number | null>(null);
  const disposedRef = useRef(false);

  useEffect(() => {
    disposedRef.current = false;
    const entries = entriesRef.current;
    const failedPaths = failedPathsRef.current;
    return () => {
      disposedRef.current = true;
      if (redrawRef.current !== null) cancelAnimationFrame(redrawRef.current);
      redrawRef.current = null;
      entries.forEach((entry) => detach(entry.image));
      entries.clear();
      failedPaths.clear();
    };
  }, []);

  const scheduleRedraw = useCallback(() => {
    if (redrawRef.current !== null || disposedRef.current) return;
    redrawRef.current = requestAnimationFrame(() => {
      redrawRef.current = null;
      if (!disposedRef.current) setRevision((current) => current + 1);
    });
  }, []);

  const beginFrame = useCallback(() => {
    frameRef.current += 1;
  }, []);

  const getImage = useCallback(
    (path: string): HTMLImageElement | null => {
      const entries = entriesRef.current;
      const frame = frameRef.current;
      if (failedPathsRef.current.has(path)) return null;

      const cached = entries.get(path);
      if (cached) {
        cached.frame = frame;
        entries.delete(path);
        entries.set(path, cached);
        return isDrawable(cached.image) ? cached.image : null;
      }

      if (entries.size >= maxEntries) {
        // Hits move to the end, so the first entry is the least recent; if even it belongs
        // to this frame, every cached figure is on screen and none can make room.
        const [oldestPath, oldest] = entries.entries().next().value ?? [];
        if (oldestPath === undefined || oldest === undefined || oldest.frame === frame) {
          return null;
        }
        detach(oldest.image);
        // Clearing the source cancels a load that is still in flight.
        oldest.image.removeAttribute("src");
        entries.delete(oldestPath);
      }

      const image = new Image();
      image.decoding = "async";
      image.onload = () => {
        detach(image);
        if (entries.get(path)?.image === image) scheduleRedraw();
      };
      image.onerror = () => {
        detach(image);
        if (entries.get(path)?.image !== image) return;
        entries.delete(path);
        failedPathsRef.current.add(path);
      };
      entries.set(path, { image, frame });
      image.src = executionFigureUrl(path);
      return null;
    },
    [maxEntries, scheduleRedraw],
  );

  return useMemo(() => ({ beginFrame, getImage, revision }), [beginFrame, getImage, revision]);
}
