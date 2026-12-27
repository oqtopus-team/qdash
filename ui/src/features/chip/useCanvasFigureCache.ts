import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { executionFigureUrl } from "@/lib/utils/executionFiles";

import type { CellFigure } from "./cellFigure";
import { loadCellThumbnail } from "./cellThumbnail";

/** Figures kept decoded at once; a 64-qubit chip with its couplings fits several times over. */
const DEFAULT_MAX_ENTRIES = 512;

export interface CanvasFigureCache {
  /** Start a drawn frame. Figures requested in the current frame are never evicted. */
  beginFrame: () => void;
  /** End a drawn frame, dropping the thumbnails still being requested that it did not use. */
  endFrame: () => void;
  /**
   * The loaded image of a cell's figure, or null while it loads, after it failed, or when the
   * cache is full of figures this frame already uses. The first call for a figure starts its
   * load, so call it only for cells on screen.
   */
  getImage: (figure: CellFigure) => HTMLImageElement | null;
  /** Bumped once per animation frame in which figures finished loading. */
  revision: number;
}

interface CacheEntry {
  image: HTMLImageElement;
  /** The frame that last requested this figure. */
  frame: number;
  /** Cancels the request of a thumbnail; null for a stored file, which the image loads itself. */
  request: AbortController | null;
  /** The object URL of a loaded thumbnail, to be revoked with the entry. */
  objectUrl: string | null;
}

function isDrawable(image: HTMLImageElement): boolean {
  return image.complete && image.naturalWidth > 0 && image.naturalHeight > 0;
}

function detach(image: HTMLImageElement): void {
  image.onload = null;
  image.onerror = null;
}

/** Stop an entry's load and free its object URL. */
function release(entry: CacheEntry): void {
  detach(entry.image);
  entry.request?.abort();
  if (entry.objectUrl !== null) URL.revokeObjectURL(entry.objectUrl);
}

/**
 * Figure images for a canvas, loaded on demand and kept in a bounded least-recently-used
 * cache. Call `beginFrame()` before and `endFrame()` after each draw, even one without cells: when the cache is full, only figures no
 * longer on screen are evicted, so more visible figures than the cache holds draw the
 * overflow as status tiles instead of evicting and reloading each other every frame. Loads
 * that finish in the same animation frame cause one `revision` bump. Figures that fail are
 * not retried until the component remounts.
 *
 * Thumbnails are requested through a queue shared by all chip cells. The first frame without a
 * cell drops its thumbnail if it has not loaded, so it never delays those on screen; each loaded
 * one holds an object URL until its entry is evicted or the component unmounts.
 *
 * The returned object changes identity with `revision`, so a draw callback that depends on
 * it redraws as figures arrive.
 */
export function useCanvasFigureCache(maxEntries = DEFAULT_MAX_ENTRIES): CanvasFigureCache {
  const [revision, setRevision] = useState(0);
  // Map insertion order is the recency order: a hit moves its entry to the end.
  const entriesRef = useRef(new Map<string, CacheEntry>());
  /** Keys of the thumbnails still being requested. */
  const requestedRef = useRef(new Set<string>());
  const failedKeysRef = useRef(new Set<string>());
  const frameRef = useRef(0);
  const redrawRef = useRef<number | null>(null);
  const disposedRef = useRef(false);

  useEffect(() => {
    disposedRef.current = false;
    const entries = entriesRef.current;
    const requested = requestedRef.current;
    const failedKeys = failedKeysRef.current;
    return () => {
      disposedRef.current = true;
      if (redrawRef.current !== null) cancelAnimationFrame(redrawRef.current);
      redrawRef.current = null;
      entries.forEach(release);
      entries.clear();
      requested.clear();
      failedKeys.clear();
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

  const endFrame = useCallback(() => {
    const entries = entriesRef.current;
    for (const key of requestedRef.current) {
      const entry = entries.get(key);
      if (!entry || entry.frame === frameRef.current) continue;
      release(entry);
      entries.delete(key);
      requestedRef.current.delete(key);
    }
  }, []);

  const getImage = useCallback(
    (figure: CellFigure): HTMLImageElement | null => {
      const { key } = figure;
      const entries = entriesRef.current;
      const requested = requestedRef.current;
      const frame = frameRef.current;
      if (failedKeysRef.current.has(key)) return null;

      const cached = entries.get(key);
      if (cached) {
        cached.frame = frame;
        entries.delete(key);
        entries.set(key, cached);
        return isDrawable(cached.image) ? cached.image : null;
      }

      if (entries.size >= maxEntries) {
        // Hits move to the end, so the first entry is the least recent; if even it belongs
        // to this frame, every cached figure is on screen and none can make room.
        const [oldestKey, oldest] = entries.entries().next().value ?? [];
        if (oldestKey === undefined || oldest === undefined || oldest.frame === frame) {
          return null;
        }
        release(oldest);
        // Clearing the source cancels a load that is still in flight.
        oldest.image.removeAttribute("src");
        entries.delete(oldestKey);
        requested.delete(oldestKey);
      }

      const image = new Image();
      const entry: CacheEntry = { image, frame, request: null, objectUrl: null };
      const fail = () => {
        if (entries.get(key) !== entry) return;
        release(entry);
        entries.delete(key);
        requested.delete(key);
        failedKeysRef.current.add(key);
      };
      image.decoding = "async";
      image.onload = () => {
        detach(image);
        if (entries.get(key) === entry) scheduleRedraw();
      };
      image.onerror = fail;
      entries.set(key, entry);

      if (figure.kind === "file") {
        image.src = executionFigureUrl(figure.path);
        return null;
      }
      entry.request = new AbortController();
      requested.add(key);
      loadCellThumbnail(figure.taskId, entry.request.signal).then((blob) => {
        // A dropped entry's late answer belongs to nobody.
        if (entries.get(key) !== entry) return;
        requested.delete(key);
        entry.objectUrl = URL.createObjectURL(blob);
        image.src = entry.objectUrl;
      }, fail);
      return null;
    },
    [maxEntries, scheduleRedraw],
  );

  return useMemo(
    () => ({ beginFrame, endFrame, getImage, revision }),
    [beginFrame, endFrame, getImage, revision],
  );
}
