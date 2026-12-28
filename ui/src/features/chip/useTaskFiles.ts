import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { getTaskResult } from "@/client/task/task";
import { isExecutionTerminal } from "@/lib/executionStatus";
import { type ChipTaskRow, detailTaskId, rowVersion } from "@/lib/utils/chipTaskRow";

import { createRequestQueue } from "@/lib/utils/requestQueue";

const MAX_CONCURRENT_RESULTS = 4;

/** Stored paths of a task result's artifacts. */
export interface TaskFiles {
  figureImages: string[];
  jsonFigures: string[];
  rawData: string[];
}

function toPathList(paths: string[] | string | null | undefined): string[] {
  if (!paths) return [];
  return Array.isArray(paths) ? paths : [paths];
}

/** The artifact paths a row or a full task result carries itself. */
export function carriedFiles(
  row: Pick<ChipTaskRow, "figure_path" | "json_figure_path" | "raw_data_path">,
): TaskFiles {
  return {
    figureImages: toPathList(row.figure_path),
    jsonFigures: toPathList(row.json_figure_path),
    rawData: toPathList(row.raw_data_path),
  };
}

interface LoadedResult {
  files: TaskFiles;
  /** The task had ended, so it writes no more files. */
  final: boolean;
}

/** Loaded results by row version; null for one that could not be loaded. */
type LoadedResults = ReadonlyMap<string, LoadedResult | null>;

/**
 * The artifact paths of `rows`. Rows read as summaries carry none, so while `enabled` their full
 * task results are loaded by ID, a few at a time. What was loaded is kept when `enabled` turns
 * off, which cancels the rest; call `refresh` before turning it on again.
 */
export function useTaskFiles(rows: readonly ChipTaskRow[], enabled: boolean) {
  const [loaded, setLoaded] = useState<LoadedResults>(() => new Map());
  const loadedRef = useRef<LoadedResults>(loaded);
  const [attempt, setAttempt] = useState(0);

  const summaries = useMemo(
    () =>
      rows.flatMap((row) => {
        const taskId = detailTaskId(row);
        return taskId !== null ? [{ taskId, version: rowVersion(row) }] : [];
      }),
    [rows],
  );

  const update = useCallback((next: LoadedResults) => {
    loadedRef.current = next;
    setLoaded(next);
  }, []);

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const enqueue = createRequestQueue(MAX_CONCURRENT_RESULTS);
    for (const { taskId, version } of summaries) {
      if (loadedRef.current.has(version)) continue;
      const record = (result: LoadedResult | null) => {
        if (controller.signal.aborted) return;
        update(new Map(loadedRef.current).set(version, result));
      };
      enqueue((signal) => getTaskResult(taskId, undefined, signal), controller.signal).then(
        ({ data }) =>
          record({ files: carriedFiles(data), final: isExecutionTerminal(data.status) }),
        () => record(null),
      );
    }
    return () => controller.abort();
  }, [enabled, summaries, attempt, update]);

  /** Ask again for the results that could not be loaded and those that may have new files. */
  const refresh = useCallback(() => {
    update(new Map([...loadedRef.current].filter(([, result]) => result?.final)));
    setAttempt((current) => current + 1);
  }, [update]);

  const files = useMemo(
    () =>
      rows.flatMap((row) => {
        if (detailTaskId(row) === null) return [carriedFiles(row)];
        return loaded.get(rowVersion(row))?.files ?? [];
      }),
    [rows, loaded],
  );

  return {
    /** Files of every row whose paths are known. */
    files,
    pendingCount: summaries.filter(({ version }) => !loaded.has(version)).length,
    failedCount: summaries.filter(({ version }) => loaded.get(version) === null).length,
    refresh,
  };
}
