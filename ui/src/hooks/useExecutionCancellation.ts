import { useQueryClient } from "@tanstack/react-query";

import { useCancelExecution } from "@/client/execution/execution";
import { getProjectId } from "@/lib/auth/session";
import { invalidateExecutions } from "@/lib/browse/invalidation";

/**
 * Requests an execution's cancellation and reloads the queries that show it. The reload belongs
 * to the mutation, not to the call, so it also happens when the user has left the page before the
 * answer, and for the project and execution the request was made for.
 */
export function useExecutionCancellation(executionId: string | null) {
  const queryClient = useQueryClient();
  return useCancelExecution({
    mutation: {
      onMutate: () => ({ projectId: getProjectId(), executionId }),
      onSuccess: (_response, _variables, requested) => {
        void invalidateExecutions(queryClient, requested.projectId, requested.executionId);
      },
    },
  });
}
