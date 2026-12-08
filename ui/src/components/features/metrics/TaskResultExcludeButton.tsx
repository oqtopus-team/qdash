"use client";

import { useEffect, useId, useState } from "react";
import { Ban, RotateCcw } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { useSetTaskResultExcluded } from "@/client/task-result/task-result";
import { formatDateTime } from "@/lib/utils/datetime";
import { isChipMetricsQuery } from "@/lib/utils/queryInvalidation";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";

interface TaskResultExcludeButtonProps {
  taskId: string;
  excluded: boolean;
  excludedReason?: string;
  excludedBy?: string | null;
  excludedAt?: string | null;
}

export function TaskResultExcludeButton({
  taskId,
  excluded,
  excludedReason,
  excludedBy,
  excludedAt,
}: TaskResultExcludeButtonProps) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState(excludedReason ?? "");
  const reasonId = useId();
  const queryClient = useQueryClient();
  const mutation = useSetTaskResultExcluded();

  useEffect(() => {
    setReason(excludedReason ?? "");
  }, [excludedReason, taskId]);

  const invalidateMetrics = async () => {
    await queryClient.invalidateQueries({ predicate: isChipMetricsQuery });
  };

  const handleExclude = async () => {
    await mutation.mutateAsync({
      taskId,
      data: { excluded: true, reason: reason.trim() },
    });
    await invalidateMetrics();
    setOpen(false);
  };

  const handleRestore = async () => {
    await mutation.mutateAsync({
      taskId,
      data: { excluded: false, reason: "" },
    });
    await invalidateMetrics();
  };

  if (excluded) {
    return (
      <div className="flex flex-col gap-1 p-2 rounded-md bg-warning/10 border border-warning/40">
        <div className="flex items-center justify-between gap-2">
          <span className="badge badge-warning badge-sm gap-1">
            <Ban className="h-3 w-3" />
            Excluded from metrics
          </span>
          <button
            type="button"
            onClick={handleRestore}
            disabled={mutation.isPending}
            className="btn btn-xs btn-ghost"
          >
            <RotateCcw data-icon="inline-start" />
            Restore
          </button>
        </div>
        {(excludedReason || excludedBy || excludedAt) && (
          <div className="text-xs text-base-content/70 space-y-0.5">
            {excludedReason && <div>Reason: {excludedReason}</div>}
            {(excludedBy || excludedAt) && (
              <div>
                {excludedBy && <span>by {excludedBy}</span>}
                {excludedBy && excludedAt && <span> · </span>}
                {excludedAt && <span>{formatDateTime(excludedAt)}</span>}
              </div>
            )}
          </div>
        )}
      </div>
    );
  }

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="btn btn-xs btn-outline btn-warning"
        disabled={mutation.isPending}
      >
        <Ban data-icon="inline-start" />
        Exclude this measurement
      </button>
      <ConfirmDialog
        open={open}
        title="Exclude this measurement"
        description="Excluded measurements are skipped on the dashboard and metrics screens. Raw data is preserved and you can restore it later."
        confirmLabel="Exclude"
        confirmIcon={<Ban data-icon="inline-start" aria-hidden="true" />}
        onConfirm={handleExclude}
        onOpenChange={setOpen}
        pending={mutation.isPending}
        tone="warning"
      >
        <label className="label mt-3" htmlFor={reasonId}>
          <span className="label-text text-sm">Reason (optional)</span>
        </label>
        <textarea
          id={reasonId}
          className="textarea textarea-bordered w-full"
          rows={3}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          placeholder="e.g. Bad fit / known cable issue"
          disabled={mutation.isPending}
        />
      </ConfirmDialog>
    </>
  );
}
