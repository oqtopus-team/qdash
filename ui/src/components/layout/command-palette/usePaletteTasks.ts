"use client";

import { useSearchParams } from "@/hooks/url-state/useSearchParams";

import { useGetTaskFileSettings, useListTaskInfo } from "@/client/task-file/task-file";

/**
 * Task definitions for the palette: those of the backend chosen in the URL, or the configured
 * default backend. Nothing is fetched unless `enabled`.
 */
export function usePaletteTasks(enabled: boolean) {
  const searchParams = useSearchParams();
  const { data: taskFileSettings } = useGetTaskFileSettings({
    query: { enabled, staleTime: 60_000 },
  });
  const defaultBackend = taskFileSettings?.data?.default_backend ?? "";
  const backend = searchParams.get("backend") || defaultBackend;
  const { data: taskInfoData, isLoading } = useListTaskInfo(
    { backend: backend || "__none__" },
    { query: { enabled: enabled && !!backend, staleTime: 60_000 } },
  );
  return { backend, tasks: taskInfoData?.data?.tasks ?? [], isLoading };
}
