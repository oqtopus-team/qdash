import {
  getGetCalibrationSessionRunQueryKey,
  useGetCalibrationSessionRun,
} from "@/client/calibration-session/calibration-session";
import { browseStaleTime } from "@/lib/browse/freshness";
import { pinnedProjectRequest, scopedQueryKey } from "@/lib/browse/scope";
import { isExecutionInProgress } from "@/lib/executionStatus";
import type { CalibrationRunStateResponse, GetCalibrationSessionRunParams } from "@/schemas";

/** Each read asks Prefect for the flow run's state, so a run is polled more slowly than one execution. */
const RUN_POLL_MS = 15_000;

/** No page that shows a run draws its figures, and a large run has thousands. */
const RUN_PARAMS = { include_figures: false } as const satisfies GetCalibrationSessionRunParams;

/** Whether the run may still change: its flow run is live, or one of its executions is. */
function runMayChange(run: CalibrationRunStateResponse): boolean {
  return (
    run.flow_status === "dispatching" ||
    run.flow_status === "running" ||
    (run.executions ?? []).some(({ status }) => isExecutionInProgress(status))
  );
}

/**
 * One run of a calibration session with its planned workflow, or nothing while `ref` or the project
 * is unknown. Pages that show the same run share the answer.
 */
export function useCalibrationRun(
  ref: { sessionId: string; runId: string } | null,
  projectId: string | null,
) {
  const { sessionId, runId } = ref ?? { sessionId: "", runId: "" };
  const { data, isLoading, isError } = useGetCalibrationSessionRun(sessionId, runId, RUN_PARAMS, {
    query: {
      queryKey: scopedQueryKey(
        projectId ?? "",
        getGetCalibrationSessionRunQueryKey(sessionId, runId, RUN_PARAMS),
      ),
      enabled: ref !== null && projectId !== null,
      staleTime: browseStaleTime("active"),
      refetchInterval: (query) => {
        const run = query.state.data?.data;
        return run && runMayChange(run) ? RUN_POLL_MS : false;
      },
    },
    request: projectId ? pinnedProjectRequest(projectId) : undefined,
  });
  return { run: data?.data, isLoading, isError };
}
