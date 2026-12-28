import { useMemo, useState } from "react";

import { downloadFiguresAsZip } from "@/client/task-result/task-result";
import type { DownloadItemCounts, DownloadOptions } from "@/features/chip/DownloadConfirmModal";
import { carriedFiles, useTaskFiles } from "@/features/chip/useTaskFiles";
import { useToast } from "@/components/ui/Toast";
import { getApiErrorMessage, parseBlobErrorBody } from "@/lib/utils/apiError";
import { type ChipTaskRow, type ChipTaskRows, detailTaskId } from "@/lib/utils/chipTaskRow";
import { saveBlob } from "@/lib/utils/download";

const DEFAULT_DOWNLOAD_OPTIONS: DownloadOptions = {
  figureImages: false,
  jsonFigures: false,
  rawData: true,
};

/**
 * Whether a task result has any figure, JSON figure, or raw data file to download. A summary does
 * not tell whether its result has raw data, so every summary of a real result counts.
 */
export function hasDownloadableArtifacts(task: ChipTaskRow | null | undefined): boolean {
  if (!task) return false;
  if (detailTaskId(task) !== null) return true;
  return Object.values(carriedFiles(task)).some((paths) => paths.length > 0);
}

interface UseGridArtifactDownloadOptions {
  /** Task results of the grid, keyed by the IDs used for selection. */
  tasksById: ChipTaskRows;
  /** IDs that "Select all" selects: the displayed targets with downloadable artifacts. */
  downloadableIds: readonly string[];
  /** Name of the ZIP archive. */
  zipFilename: string;
}

/**
 * Selection and ZIP download of task artifacts from a chip grid.
 *
 * The paths of results read as summaries are loaded once the confirmation dialog opens. A failed
 * download keeps the dialog, options, and selection so it can be retried.
 */
export function useGridArtifactDownload({
  tasksById,
  downloadableIds,
  zipFilename,
}: UseGridArtifactDownloadOptions) {
  const toast = useToast();
  const [isSelecting, setIsSelecting] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [isDownloading, setIsDownloading] = useState(false);
  const [isConfirmOpen, setIsConfirmOpen] = useState(false);
  const [options, setOptions] = useState<DownloadOptions>(DEFAULT_DOWNLOAD_OPTIONS);

  const selectedRows = useMemo(
    () => [...selectedIds].flatMap((id) => tasksById[id] ?? []),
    [selectedIds, tasksById],
  );
  const {
    files,
    pendingCount,
    failedCount,
    refresh: refreshFiles,
  } = useTaskFiles(selectedRows, isConfirmOpen);

  const counts = useMemo(() => {
    const result: DownloadItemCounts = { figureImages: 0, jsonFigures: 0, rawData: 0 };
    for (const { figureImages, jsonFigures, rawData } of files) {
      result.figureImages += figureImages.length;
      result.jsonFigures += jsonFigures.length;
      result.rawData += rawData.length;
    }
    return result;
  }, [files]);

  const openConfirm = () => {
    // A task still running the last time may have written files since, without its row changing.
    refreshFiles();
    setIsConfirmOpen(true);
  };
  const closeConfirm = () => setIsConfirmOpen(false);

  const toggle = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  const selectAll = () => setSelectedIds(new Set(downloadableIds));
  const clear = () => setSelectedIds(new Set());

  const start = () => {
    setIsSelecting(true);
    selectAll();
  };

  const cancel = () => {
    setIsSelecting(false);
    setSelectedIds(new Set());
  };

  const download = async () => {
    // An archive of the paths known so far would silently miss files.
    if (pendingCount > 0) return;

    const paths = files.flatMap(({ figureImages, jsonFigures, rawData }) => [
      ...(options.figureImages ? figureImages : []),
      ...(options.jsonFigures ? jsonFigures : []),
      ...(options.rawData ? rawData : []),
    ]);
    if (paths.length === 0) return;

    setIsDownloading(true);
    try {
      const response = await downloadFiguresAsZip(
        { paths, filename: zipFilename },
        { responseType: "blob" },
      );
      saveBlob(response.data as Blob, zipFilename);

      closeConfirm();
      cancel();
    } catch (error) {
      // Keep the dialog, options and selection so the download can be retried.
      toast.error(
        getApiErrorMessage(await parseBlobErrorBody(error), "Download failed. Please try again."),
      );
    } finally {
      setIsDownloading(false);
    }
  };

  return {
    isSelecting,
    selectedIds,
    availableCount: downloadableIds.length,
    isDownloading,
    isConfirmOpen,
    openConfirm,
    closeConfirm,
    /** Selected results whose files are still being looked up, while the dialog is open. */
    pendingCount,
    /** Selected results whose files could not be looked up; a download leaves them out. */
    failedCount,
    refreshFiles,
    options,
    setOptions,
    counts,
    toggle,
    selectAll,
    clear,
    start,
    cancel,
    download,
  };
}

export type GridArtifactDownload = ReturnType<typeof useGridArtifactDownload>;
