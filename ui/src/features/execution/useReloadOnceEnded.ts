import { useEffect, useRef } from "react";

import { useQueryClient } from "@tanstack/react-query";

import {
  invalidateBrowseResource,
  invalidateExecutions,
  invalidateTaskResults,
} from "@/lib/browse/invalidation";
import { isExecutionTerminal } from "@/lib/executionStatus";

/**
 * Reloads what is shown of the execution once it ends. Its tasks are polled apart from its status,
 * so the poll that reports the end stops the others before they have read the last results.
 */
export function useReloadOnceEnded(
  executionId: string,
  projectId: string | null,
  status: string | undefined,
) {
  const queryClient = useQueryClient();
  const runningExecutionId = useRef<string | null>(null);
  useEffect(() => {
    if (!status) return;
    if (!isExecutionTerminal(status)) {
      runningExecutionId.current = executionId;
    } else if (runningExecutionId.current === executionId) {
      runningExecutionId.current = null;
      void invalidateExecutions(queryClient, projectId, executionId);
      void invalidateTaskResults(queryClient, projectId);
      // The run's workflow shows this execution's status and may have moved on to the next one.
      if (projectId) void invalidateBrowseResource(queryClient, projectId, "/calibration-sessions");
    }
  }, [queryClient, executionId, projectId, status]);
}
