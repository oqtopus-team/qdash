import { useEffect, useState } from "react";

import { ImageOff } from "lucide-react";

import { TaskFigure } from "@/components/charts/TaskFigure";

import type { CellFigure } from "@/components/canvas/cellFigure";
import { loadCellThumbnail } from "@/components/canvas/cellThumbnail";

/** The object URL of a thumbnail while mounted; undefined while it loads, null when it failed. */
function useThumbnailUrl(taskId: string): string | null | undefined {
  const [loadedUrl, setLoadedUrl] = useState<string | null>();

  useEffect(() => {
    const controller = new AbortController();
    let url: string | null = null;
    loadCellThumbnail(taskId, controller.signal).then(
      (blob) => {
        if (controller.signal.aborted) return;
        url = URL.createObjectURL(blob);
        setLoadedUrl(url);
      },
      () => {
        if (!controller.signal.aborted) setLoadedUrl(null);
      },
    );
    return () => {
      controller.abort();
      if (url !== null) URL.revokeObjectURL(url);
    };
  }, [taskId]);

  return loadedUrl;
}

/**
 * One thumbnail. The parent keys it by figure: its URL is revoked once another figure takes the
 * cell, so none of its state may outlive that, even when the cell returns to the same figure.
 */
function ThumbnailImage({ taskId, alt }: { taskId: string; alt: string }) {
  const url = useThumbnailUrl(taskId);
  const [isBroken, setIsBroken] = useState(false);

  if (url === undefined) {
    return (
      <span className="skeleton block h-full w-full rounded-none" data-testid="thumbnail-loading" />
    );
  }
  if (url === null || isBroken) {
    return (
      <span
        className="flex h-full w-full items-center justify-center bg-base-200 text-base-content/60"
        title="Figure unavailable"
        data-testid="thumbnail-unavailable"
      >
        <ImageOff className="size-4" aria-hidden="true" />
      </span>
    );
  }
  return (
    <img
      src={url}
      alt={alt}
      draggable={false}
      decoding="async"
      className="h-full w-full object-contain"
      onError={() => setIsBroken(true)}
    />
  );
}

/** The figure of a chip cell, filling its box: the stored file, or a thumbnail loaded by task ID. */
export function CellFigureImage({ figure, qid }: { figure: CellFigure; qid: string }) {
  if (figure.kind === "file") {
    return (
      <TaskFigure
        path={figure.path}
        qid={qid}
        className="w-full h-full object-contain"
        hideExpandButton
      />
    );
  }
  return <ThumbnailImage key={figure.key} taskId={figure.taskId} alt={`Result for QID ${qid}`} />;
}
