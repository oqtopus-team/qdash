import { ImageOff } from "lucide-react";
import { useState } from "react";

import type { FigureSnapshot } from "@/features/task-results/browse/figurePreviewCache";

interface FigureImageProps {
  figure: FigureSnapshot;
  /** Empty when the surrounding control already names the figure. */
  alt: string;
  /** Show the reason beside the icon when there is no image. */
  showReason?: boolean;
}

/** One figure image filling its box, or a placeholder of the same size. */
export function FigureImage({ figure, alt, showReason = false }: FigureImageProps) {
  // Keyed by URL, so another figure in the same place gets its own chance to decode.
  const [brokenUrl, setBrokenUrl] = useState<string | null>(null);

  if (figure.status === "loading") {
    return <span className="skeleton block h-full w-full rounded-none" data-figure="loading" />;
  }
  if (figure.status !== "ready" || figure.url === brokenUrl) {
    const reason = figure.status === "missing" ? "Figure not found" : "Figure unavailable";
    return (
      <span
        className="flex h-full w-full flex-col items-center justify-center gap-1 bg-base-200 text-base-content/60"
        data-figure="unavailable"
        title={reason}
      >
        <ImageOff className="h-4 w-4" aria-hidden="true" />
        {showReason && <span className="text-xs">{reason}</span>}
      </span>
    );
  }
  return (
    <img
      src={figure.url}
      alt={alt}
      draggable={false}
      decoding="async"
      className="h-full w-full object-contain"
      onError={() => setBrokenUrl(figure.url)}
    />
  );
}
