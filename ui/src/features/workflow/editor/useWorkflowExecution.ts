import { useNavigate } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { ExecuteFlowRequest, ExecuteFlowResponse, ExecutionResponseDetail } from "@/schemas";
import type { AxiosResponse } from "axios";

import { useToast } from "@/components/ui/Toast";
import {
  getGetExecutionLockStatusQueryKey,
  useCancelExecution,
  useGetExecution,
  useGetExecutionLockStatus,
} from "@/client/execution/execution";
import { executeFlow } from "@/client/flow/flow";
import type { JourneyContext } from "@/features/first-calibration/useFirstCalibrationJourney";
import { executionHref } from "@/features/first-calibration/journeyProgress";
import { getProjectId } from "@/lib/auth/session";
import { invalidateExecutions } from "@/lib/browse/invalidation";
import { isExecutionTerminal } from "@/lib/executionStatus";
import { calibrationSessionHref } from "@/lib/agentChat/chatCalibrationSession";
import { getApiErrorMessage } from "@/lib/utils/apiError";

/** The flow, chip and user of the run started last from this editor. */
export interface LastRun {
  flowName: string;
  chipId: string;
  username: string;
}

/**
 * The editor's runs: starting one, following the last one started until it ends, and cancelling
 * it. `onRunStopped` is called once when that run fails or is cancelled.
 */
export function useWorkflowExecution({ onRunStopped }: { onRunStopped: () => void }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();

  const [lastExecutionId, setLastExecutionId] = useState<string | null>(null);
  const [lastFlowRunId, setLastFlowRunId] = useState<string | null>(null);
  const [lastRun, setLastRun] = useState<LastRun | null>(null);
  const reportedTerminalExecution = useRef<string | null>(null);

  // Fetch execution lock status (refresh every 5 seconds)
  const { data: lockStatus } = useGetExecutionLockStatus({
    query: {
      refetchInterval: 5000,
    },
  });

  const { data: executionResponse } = useGetExecution(lastExecutionId ?? "", undefined, {
    query: {
      enabled: Boolean(lastExecutionId),
      refetchInterval: (query) => {
        const status = (query.state.data?.data as ExecutionResponseDetail | undefined)?.status;
        return isExecutionTerminal(status) ? false : 2000;
      },
    },
  });
  const latestExecution = executionResponse?.data as ExecutionResponseDetail | undefined;

  useEffect(() => {
    if (!lastExecutionId || !latestExecution) return;
    if (!["failed", "cancelled"].includes(latestExecution.status)) return;
    if (reportedTerminalExecution.current === lastExecutionId) return;

    reportedTerminalExecution.current = lastExecutionId;
    const message = latestExecution.message || `Flow execution ${latestExecution.status}`;
    toast.error(message);
    onRunStopped();
  }, [lastExecutionId, latestExecution, toast, onRunStopped]);

  // Run answers are checked against the user and project they were submitted in; one that
  // lands after a project switch is dropped instead of updating this page or the guide.
  const executeMutation = useMutation({
    mutationFn: ({
      name: flowName,
      data: request,
    }: {
      name: string;
      data: ExecuteFlowRequest;
      context: JourneyContext;
    }) => executeFlow(flowName, request),
    onSuccess: (response: AxiosResponse<ExecuteFlowResponse>, variables) => {
      if (!variables.context.isCurrent()) return;
      const execId = response.data.execution_id || null;
      const runChipId = variables.data.parameters?.chip_id;
      // The first calibration guide follows this run when it is the guide's flow and chip.
      let followedByJourney = false;
      if (execId && typeof runChipId === "string") {
        // Checked before recording: a guide paused or restarted during the request stays put.
        const follows = variables.context.followsSubmittedJourney();
        const journeyAfter = variables.context.record({
          type: "runStarted",
          flowName: variables.name,
          chipId: runChipId,
          executionId: execId,
        });
        followedByJourney =
          follows &&
          journeyAfter?.executionId === execId &&
          journeyAfter.flowName === variables.name &&
          journeyAfter.chipId === runChipId;
      }
      setLastExecutionId(execId);
      setLastFlowRunId(response.data.flow_run_id || null);
      setLastRun({
        flowName: variables.name,
        chipId: typeof runChipId === "string" ? runChipId : "",
        username: String(variables.data.parameters?.username ?? ""),
      });
      // The run's calibration session: an automatic one, or none when the server does not
      // group runs automatically.
      const calibrationSessionId = response.data.calibration_session_id;
      toast.success(`Flow execution started! Execution ID: ${execId || "N/A"}`, {
        ...(calibrationSessionId
          ? {
              action: {
                label: "Open calibration session",
                onClick: () =>
                  navigate({ href: calibrationSessionHref(calibrationSessionId, null) }),
              },
            }
          : {}),
      });
      // The guide's run opens on its execution page, where the guide follows its progress.
      if (followedByJourney && execId && typeof runChipId === "string") {
        void navigate({ href: executionHref(runChipId, execId) });
      }
    },
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({
          queryKey: getGetExecutionLockStatusQueryKey(),
        }),
        queryClient.invalidateQueries({ queryKey: ["execution-availability"] }),
      ]),
  });

  const cancelMutation = useCancelExecution({
    mutation: {
      // Read before the request: the project or the run may be another one when it is answered.
      onMutate: () => ({ projectId: getProjectId(), executionId: lastExecutionId }),
      onSuccess: (_response, _variables, { projectId, executionId }) => {
        void invalidateExecutions(queryClient, projectId, executionId);
        toast.success("Cancellation requested successfully");
      },
      onError: (error: unknown) => {
        toast.error(getApiErrorMessage(error, "Failed to cancel execution"));
      },
    },
  });

  const canCancel =
    !!lastFlowRunId &&
    !!lockStatus?.data.lock &&
    latestExecution?.status !== "cancelling" &&
    !isExecutionTerminal(latestExecution?.status);

  const cancelRun = () => {
    if (lastFlowRunId) cancelMutation.mutate({ flowRunId: lastFlowRunId });
  };

  return {
    executeMutation,
    cancelMutation,
    cancelRun,
    canCancel,
    isLocked: Boolean(lockStatus?.data.lock),
    lastExecutionId,
    lastRun,
    latestExecution,
  };
}
