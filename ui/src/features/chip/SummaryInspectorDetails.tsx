import { RotateCw } from "lucide-react";

import { getGetTaskResultQueryKey, useGetTaskResult } from "@/client/task/task";
import { type ChipTaskRow, rowVersion } from "@/lib/utils/chipTaskRow";

import { cellFigure } from "@/components/canvas/cellFigure";
import { CellFigureImage } from "./CellFigureImage";
import { TaskInspectorDetails } from "./TaskInspectorDetails";

interface SummaryInspectorDetailsProps {
  taskName: string;
  /** The selected result as the chip view holds it, without parameters or artifact paths. */
  summary: ChipTaskRow;
  taskId: string;
  /** ID the figures belong to, such as "12" or "0-1". */
  figureId: string;
}

/**
 * Inspector details of a result the chip view read as a summary. The summary and the thumbnail
 * show at once; the full result is loaded for this selection and replaces them when it arrives.
 */
export function SummaryInspectorDetails({
  taskName,
  summary,
  taskId,
  figureId,
}: SummaryInspectorDetailsProps) {
  const {
    data: response,
    isFetching,
    refetch,
  } = useGetTaskResult(taskId, {
    // A result loaded for an earlier state of the task, such as while it ran, must not stand in
    // for the one the summary describes. The usual key stays the prefix, so invalidating it works.
    query: { queryKey: [...getGetTaskResultQueryKey(taskId), rowVersion(summary)] },
  });
  if (response) {
    return <TaskInspectorDetails taskName={taskName} task={response.data} figureId={figureId} />;
  }

  const figure = cellFigure(summary);
  return (
    <TaskInspectorDetails
      taskName={taskName}
      task={summary}
      figureId={figureId}
      figurePlaceholder={figure && <CellFigureImage figure={figure} qid={figureId} />}
      detailsNotice={
        isFetching ? (
          <p role="status" className="flex items-center gap-2 text-xs text-base-content/60">
            <span className="loading loading-spinner loading-xs" aria-hidden="true" />
            Loading parameters and artifacts
          </p>
        ) : (
          <div
            role="alert"
            className="flex items-center justify-between gap-3 rounded-field border border-error/30 bg-error/10 px-3 py-2 text-xs text-base-content"
          >
            <span>Parameters and artifacts could not be loaded</span>
            <button type="button" className="btn btn-xs" onClick={() => void refetch()}>
              <RotateCw data-icon="inline-start" aria-hidden="true" />
              Retry
            </button>
          </div>
        )
      }
    />
  );
}
