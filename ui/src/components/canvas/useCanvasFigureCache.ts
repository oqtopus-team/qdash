import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { executionFigureUrl } from "@/lib/utils/executionFiles";

import type { CellFigure } from "./cellFigure";
import { loadCellThumbnail } from "./cellThumbnail";
import { createFigureMipCache } from "./figureMipCache";

/** Figures kept decoded at once; a 64-qubit chip with its couplings fits several times over. */
const DEFAULT_MAX_ENTRIES = 512;

/**
 * The share of the cache previews may take. Each decodes to about 2 MB, twenty times a
 * thumbnail, and must leave room for the thumbnails that other cells on screen need.
 */
const PREVIEW_SHARE = 1 / 4;

export interface CanvasFigureCache {
  /** Start a drawn frame. Figures requested in the current frame are never evicted. */
  beginFrame: () => void;
  /** End a drawn frame, dropping the figures still being requested that it did not use. */
  endFrame: () => void;
  /**
   * The loaded image of a cell's figure for a card of `width` x `height` device pixels, or null
   * while it loads, after it failed, or when the cache is full of figures this frame already
   * uses. The first call for a figure starts its load, so call it only for cells on screen.
   *
   * A card that would enlarge its thumbnail also loads the preview, and keeps the thumbnail
   * until the preview is ready.
   */
  getImage: (figure: CellFigure, width: number, height: number) => HTMLImageElement | null;
  /**
   * What to draw for a loaded image shown at `width` x `height` device pixels: a downscaled
   * copy, kept until the figure is evicted or needs another size, or the image itself.
   */
  getScaledSource: (image: HTMLImageElement, width: number, height: number) => CanvasImageSource;
  /** Maximum number of figures held in the cache at once. */
  readonly maxEntries: number;
  /** Bumped once per animation frame in which figures finished loading. */
  revision: number;
}

interface CacheEntry {
  image: HTMLImageElement;
  isPreview: boolean;
  /** The frame that last requested this figure. */
  frame: number;
  /** Cancels an API request; null for a stored file, which the image loads itself. */
  request: AbortController | null;
  /** The object URL of a loaded thumbnail or preview, to be revoked with the entry. */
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
 * Thumbnails and previews are requested through a queue shared by all chip cells. The first frame
 * that does not use one drops it if it has not loaded, so it never delays those on screen; each
 * loaded one holds an object URL until its entry is evicted or the component unmounts.
 *
 * The returned object changes identity with `revision`, so a draw callback that depends on
 * it redraws as figures arrive.
 */
export function useCanvasFigureCache(maxEntries = DEFAULT_MAX_ENTRIES): CanvasFigureCache {
  const [revision, setRevision] = useState(0);
  // Map insertion order is the recency order: a hit moves its entry to the end.
  const entriesRef = useRef(new Map<string, CacheEntry>());
  const [mips] = useState(() => createFigureMipCache());
  /** Keys of the thumbnails and previews still being requested. */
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
      mips.clear();
      requested.clear();
      failedKeys.clear();
    };
  }, [mips]);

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
    mips.trim(frameRef.current);
  }, [mips]);

  const getScaledSource = useCallback(
    (image: HTMLImageElement, width: number, height: number) =>
      mips.select(image, width, height, frameRef.current),
    [mips],
  );

  /** The loaded image of a figure or its preview, starting its load on the first call. */
  const getLoaded = useCallback(
    (figure: CellFigure, isPreview: boolean): HTMLImageElement | null => {
      const key = isPreview ? `${figure.key}:preview` : figure.key;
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

      // Hits move to the end, so the first entry is the least recent; if even it belongs to
      // this frame, every cached figure is on screen and none can make room.
      const evict = ([oldestKey, oldest]: [string, CacheEntry]): boolean => {
        if (oldest.frame === frame) return false;
        release(oldest);
        mips.release(oldest.image);
        // Clearing the source cancels a load that is still in flight.
        oldest.image.removeAttribute("src");
        entries.delete(oldestKey);
        requested.delete(oldestKey);
        return true;
      };
      if (isPreview) {
        const previews = [...entries].filter(([, { isPreview: held }]) => held);
        const maxPreviews = Math.ceil(maxEntries * PREVIEW_SHARE);
        if (previews.length >= maxPreviews && !evict(previews[0])) return null;
      }
      const [oldest] = entries;
      if (entries.size >= maxEntries && !evict(oldest)) return null;

      const image = new Image();
      const entry: CacheEntry = { image, isPreview, frame, request: null, objectUrl: null };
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
      const variant = isPreview ? "preview" : "thumbnail";
      loadCellThumbnail(figure.taskId, entry.request.signal, variant).then((blob) => {
        // A dropped entry's late answer belongs to nobody.
        if (entries.get(key) !== entry) return;
        requested.delete(key);
        entry.objectUrl = URL.createObjectURL(blob);
        image.src = entry.objectUrl;
      }, fail);
      return null;
    },
    [maxEntries, mips, scheduleRedraw],
  );

  const getImage = useCallback(
    (figure: CellFigure, width: number, height: number): HTMLImageElement | null => {
      const image = getLoaded(figure, false);
      if (!image || figure.kind === "file") return image;
      const isEnlarged = width > image.naturalWidth && height > image.naturalHeight;
      return (isEnlarged ? getLoaded(figure, true) : null) ?? image;
    },
    [getLoaded],
  );

  return useMemo(
    () => ({ beginFrame, endFrame, getImage, getScaledSource, maxEntries, revision }),
    [beginFrame, endFrame, getImage, getScaledSource, maxEntries, revision],
  );
}
