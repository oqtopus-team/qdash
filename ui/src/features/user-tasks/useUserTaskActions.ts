import { useQueryClient } from "@tanstack/react-query";

import type { Query } from "@tanstack/react-query";

import { useDeleteUserTask, useUpdateUserTask } from "@/client/user-task/user-task";
import { useToast } from "@/components/ui/Toast";
import { getApiErrorMessage } from "@/lib/utils/apiError";

/** Project task lists and details, and the task catalogs that list enabled project tasks. */
function isUserTaskOrCatalogQuery(query: Query): boolean {
  const key = query.queryKey[0];
  return key === "taskList" || (typeof key === "string" && key.startsWith("/user-tasks"));
}

/** Enable, disable, and delete a project task, refreshing every view that lists it. */
export function useUserTaskActions() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const refresh = () => queryClient.invalidateQueries({ predicate: isUserTaskOrCatalogQuery });

  const update = useUpdateUserTask({
    mutation: {
      onSuccess: (response) =>
        toast.success(
          `${response.data.task_name} ${response.data.enabled ? "enabled" : "disabled"}`,
        ),
      onError: (error) => toast.error(getApiErrorMessage(error, "Failed to update the task")),
      onSettled: refresh,
    },
  });
  const remove = useDeleteUserTask({
    mutation: {
      onSuccess: (_response, { taskName }) => toast.success(`Deleted ${taskName}`),
      onError: (error) => toast.error(getApiErrorMessage(error, "Failed to delete the task")),
      onSettled: refresh,
    },
  });

  return {
    setEnabled: (backend: string, taskName: string, enabled: boolean) =>
      update.mutate({ backend, taskName, data: { enabled } }),
    remove: (backend: string, taskName: string, onDeleted: () => void) =>
      remove.mutate({ backend, taskName }, { onSuccess: onDeleted }),
    isUpdating: update.isPending,
    isDeleting: remove.isPending,
  };
}
