/** Copies stop shrinking here: smaller ones save nothing and lose detail. */
const MIN_MIP_PX = 64;

/** Pixels the copies may hold before those off screen are freed: 64 MB at 4 bytes each. */
const DEFAULT_MAX_PIXELS = 16 * 1024 * 1024;

interface Mip {
  canvas: HTMLCanvasElement;
  /** How many times the image was halved. */
  level: number;
  /** The frame that last drew this copy. */
  frame: number;
}

interface FigureMipCache {
  /**
   * The source to draw `image` from at `width` x `height` device pixels: a downscaled copy, or
   * the image itself when it is already small enough or cannot be copied.
   */
  select: (
    image: HTMLImageElement,
    width: number,
    height: number,
    frame: number,
  ) => CanvasImageSource;
  /** Free the least recently drawn copies over the pixel budget, except those of `frame`. */
  trim: (frame: number) => void;
  /** Free the copy of an image. */
  release: (image: HTMLImageElement) => void;
  clear: () => void;
}

/**
 * How many times to halve an image drawn at `targetWidth` x `targetHeight`, so that at most a
 * 2x reduction is left for the draw itself.
 */
export function figureMipLevel(
  width: number,
  height: number,
  targetWidth: number,
  targetHeight: number,
): number {
  let level = 0;
  let [w, h] = [width, height];
  while (w > targetWidth * 2 && h > targetHeight * 2 && Math.max(w, h) / 2 >= MIN_MIP_PX) {
    [w, h] = [Math.ceil(w / 2), Math.ceil(h / 2)];
    level += 1;
  }
  return level;
}

function freeCanvas(canvas: HTMLCanvasElement): void {
  // A dropped canvas keeps its pixels until garbage collection; an empty one has none.
  canvas.width = 0;
  canvas.height = 0;
}

function halve(source: HTMLCanvasElement | HTMLImageElement): HTMLCanvasElement | null {
  const isImage = source instanceof HTMLImageElement;
  const canvas = document.createElement("canvas");
  canvas.width = Math.ceil((isImage ? source.naturalWidth : source.width) / 2);
  canvas.height = Math.ceil((isImage ? source.naturalHeight : source.height) / 2);
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    freeCanvas(canvas);
    return null;
  }
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(source, 0, 0, canvas.width, canvas.height);
  return canvas;
}

/**
 * Downscaled copies of figures, made by halving step by step: shrinking a large plot to a small
 * card in one draw skips pixels and breaks thin lines.
 *
 * Each image keeps only the copy of the size it was last drawn at. That copy is under twice the
 * drawn size (or 128px), so the copies on screen stay proportional to the canvas however large
 * the figures are; a full chain per figure would not.
 */
export function createFigureMipCache(maxPixels = DEFAULT_MAX_PIXELS): FigureMipCache {
  // Map insertion order is the recency order: a drawn copy moves to the end.
  const mips = new Map<HTMLImageElement, Mip>();
  let pixels = 0;

  const release = (image: HTMLImageElement) => {
    const mip = mips.get(image);
    if (!mip) return;
    mips.delete(image);
    pixels -= mip.canvas.width * mip.canvas.height;
    freeCanvas(mip.canvas);
  };

  const build = (image: HTMLImageElement, level: number): HTMLCanvasElement | null => {
    const held = mips.get(image);
    // Zooming out continues from the held copy; zooming in starts over from the image.
    const start = held && held.level < level ? held : null;
    let current = start?.canvas ?? null;
    for (let step = start?.level ?? 0; step < level; step += 1) {
      const next = halve(current ?? image);
      if (current && current !== start?.canvas) freeCanvas(current);
      if (!next) return null;
      current = next;
    }
    return current;
  };

  return {
    select: (image, width, height, frame) => {
      // Only a real image element has pixels to copy.
      if (!(image instanceof HTMLImageElement)) return image;
      const level = figureMipLevel(image.naturalWidth, image.naturalHeight, width, height);
      const held = mips.get(image);
      if (held?.level === level) {
        held.frame = frame;
        mips.delete(image);
        mips.set(image, held);
        return held.canvas;
      }
      const canvas = level > 0 ? build(image, level) : null;
      release(image);
      if (!canvas) return image;
      mips.set(image, { canvas, level, frame });
      pixels += canvas.width * canvas.height;
      return canvas;
    },
    trim: (frame) => {
      for (const [image, mip] of mips) {
        if (pixels <= maxPixels || mip.frame === frame) return;
        release(image);
      }
    },
    release,
    clear: () => [...mips.keys()].forEach(release),
  };
}
