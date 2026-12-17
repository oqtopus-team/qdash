import { useGetTaskFileSettings, useListTaskInfo } from "@/client/task-file/task-file";

/**
 * Task definitions of the configured default backend. The task list waits for the task-file
 * settings so a deployment never asks for a guessed backend before its own is known.
 */
export function useDefaultBackendTaskInfo({ enabled = true }: { enabled?: boolean } = {}) {
  const settingsQuery = useGetTaskFileSettings({ query: { enabled } });
  const backend = settingsQuery.data?.data?.default_backend ?? "";
  const taskInfoQuery = useListTaskInfo(
    { backend },
    { query: { enabled: enabled && Boolean(backend) } },
  );
  return {
    backend,
    taskInfoData: taskInfoQuery.data,
    isLoading: settingsQuery.isLoading || taskInfoQuery.isLoading,
  };
}
