"use client";

import { useState } from "react";

import { useMutation, useQueryClient } from "@tanstack/react-query";

import { archiveFlow } from "@/client/flow/flow";
import { useToast } from "@/components/ui/Toast";
import { getProjectId } from "@/lib/auth/session";
import { invalidateArchivedFlows, pausedSchedulesMessage, workflowCount } from "@/lib/flowArchive";
import { runFlowsSequentially } from "@/lib/flowDeletion";

interface ArchiveBatch {
  names: string[];
  archived: boolean;
}

/**
 * Archive or restore workflows one at a time, then refresh every view of them. Each outcome is
 * reported in a toast, with the count of schedules an archive stopped.
 */
export function useFlowArchiveBatch({ onDone }: { onDone?: (changed: string[]) => void } = {}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [progress, setProgress] = useState(0);

  const mutation = useMutation({
    mutationFn: ({ names, archived }: ArchiveBatch) => {
      setProgress(0);
      // Pin the batch to the project selected when it started, so switching projects while it
      // runs cannot archive a same-named workflow in the other project.
      const projectId = getProjectId();
      const request = projectId
        ? { headers: { "Content-Type": "application/json", "X-Project-Id": projectId } }
        : undefined;
      return runFlowsSequentially(
        names,
        async (name) => (await archiveFlow(name, { archived }, request)).data,
        setProgress,
      );
    },
    onSuccess: async ({ succeeded, failed }, { names, archived }) => {
      const changed = succeeded.map((entry) => entry.name);
      const verb = archived ? "Archived" : "Restored";
      if (changed.length > 0) {
        const paused = succeeded.reduce(
          (sum, entry) => sum + (entry.result.paused_schedules ?? 0),
          0,
        );
        toast.success(
          changed.length === 1 && names.length === 1
            ? `${verb} ${changed[0]}`
            : `${verb} ${workflowCount(changed.length)}`,
          { description: pausedSchedulesMessage(paused) ?? undefined },
        );
      }
      if (failed.length > 0) {
        toast.error(
          `Failed to ${archived ? "archive" : "restore"} ${failed.length} of ${workflowCount(names.length)}`,
          {
            description: failed.map((failure) => `${failure.name}: ${failure.message}`).join("\n"),
          },
        );
      }
      // Refresh first, so a view closed by onDone never shows the stale archive state.
      await invalidateArchivedFlows(queryClient, names);
      onDone?.(changed);
    },
  });

  return {
    archive: (names: string[]) => mutation.mutate({ names, archived: true }),
    restore: (names: string[]) => mutation.mutate({ names, archived: false }),
    /** The batch running now, or undefined when idle. */
    pending: mutation.isPending ? mutation.variables : undefined,
    progress,
  };
}
