import type { FigurePreviewVariant, FigureRequest } from "@/lib/browse/figureRenditionCache";

import type { MatrixCell } from "./executionQubitMatrix";

/** The first figure of a task is the one its card shows. */
const FIGURE_INDEX = 0;

/** Decoded figure images kept at once: several cards of thumbnails, with room for the last view. */
const MAX_DECODED_IMAGES = 256;

/** A task that has not started has no figure yet; asking would only fill the cache with misses. */
export function hasStarted({ status }: Pick<MatrixCell, "status">): boolean {
  return status !== "pending" && status !== "scheduled";
}

/**
 * Changes when a task may have written its figures again: the matrix entry carries no end time,
 * so its status and elapsed time stand in for it.
 */
function cellVersion({ status, elapsedTime }: Pick<MatrixCell, "status" | "elapsedTime">): string {
  return `${status}:${elapsedTime ?? ""}`;
}

/**
 * The cache request for one rendition of a cell's first figure. The cells drawn on a card and
 * the preview of a hovered cell build the same request, so each figure is loaded once for both.
 */
export function cellFigureRequest(
  cell: Pick<MatrixCell, "taskId" | "status" | "elapsedTime">,
  variant: FigurePreviewVariant,
): FigureRequest {
  return { taskId: cell.taskId, version: cellVersion(cell), figureIndex: FIGURE_INDEX, variant };
}

interface DecodedImage {
  image: HTMLImageElement;
  /** Told once when the image finishes loading; empty once it has. */
  listeners: Set<() => void>;
}

// Map insertion order is the recency order: a use moves its entry to the end.
const decodedImages = new Map<string, DecodedImage>();

function detach({ image, listeners }: DecodedImage): void {
  image.onload = null;
  image.onerror = null;
  listeners.clear();
}

/** True once the image has pixels a canvas can draw. */
export function isDrawableImage(image: HTMLImageElement): boolean {
  return image.complete && image.naturalWidth > 0;
}

/**
 * The image element of a figure's object URL, decoded once and shared by every canvas that
 * draws it. `onLoad` runs when a still-loading image finishes, so the caller can draw again;
 * an image that is drawable already needs no such call. The least recently used images are
 * forgotten past a bound; the cache that owns the URLs may revoke them meanwhile, which leaves a
 * decoded image drawable.
 */
export function decodedFigureImage(url: string, onLoad: () => void): HTMLImageElement {
  const held = decodedImages.get(url);
  if (held) {
    decodedImages.delete(url);
    decodedImages.set(url, held);
    if (!isDrawableImage(held.image) && held.image.onload) held.listeners.add(onLoad);
    return held.image;
  }

  const image = new Image();
  const entry: DecodedImage = { image, listeners: new Set([onLoad]) };
  image.decoding = "async";
  image.onload = () => {
    const listeners = [...entry.listeners];
    detach(entry);
    for (const listener of listeners) listener();
  };
  image.onerror = () => detach(entry);
  image.src = url;
  decodedImages.set(url, entry);

  if (decodedImages.size > MAX_DECODED_IMAGES) {
    const [oldestUrl] = decodedImages.keys();
    const oldest = decodedImages.get(oldestUrl);
    if (oldest) {
      detach(oldest);
      // Clearing the source cancels a load that is still in flight.
      oldest.image.removeAttribute("src");
    }
    decodedImages.delete(oldestUrl);
  }
  return image;
}
