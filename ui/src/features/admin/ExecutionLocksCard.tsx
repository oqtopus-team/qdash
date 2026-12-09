"use client";

import { useState } from "react";

import { useQueryClient } from "@tanstack/react-query";
import { ListChecks, RefreshCw, TriangleAlert, Unlock } from "lucide-react";

import {
  getListAdminExecutionLocksQueryKey,
  useForceReleaseAdminExecutionLock,
  useListAdminExecutionLocks,
  useReconcileAdminExecutionLock,
} from "@/client/admin/admin";
import { getGetExecutionLockStatusQueryKey } from "@/client/execution/execution";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { useToast } from "@/components/ui/Toast";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import { formatDateTime } from "@/lib/utils/datetime";
import type { AdminExecutionLockItem } from "@/schemas";

type ReleaseTarget = {
  projectId: string;
  projectLabel: string;
  /** Claim owner to release; null releases every claim on the project. */
  executionId: string | null;
};

const STATUS_BADGE: Record<string, string> = {
  running: "badge-info",
  scheduled: "badge-ghost",
  cancelling: "badge-warning",
};

function projectLabel(lock: AdminExecutionLockItem): string {
  return lock.project_name ?? lock.project_id;
}

/** Admin view of held execution locks with reconcile and force-release recovery actions. */
export function ExecutionLocksCard() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [releaseTarget, setReleaseTarget] = useState<ReleaseTarget | null>(null);
  const { data, isError, isLoading, isFetching, refetch } = useListAdminExecutionLocks();
  const locks = data?.data.locks ?? [];

  const invalidateLocks = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: getListAdminExecutionLocksQueryKey() }),
      queryClient.invalidateQueries({ queryKey: getGetExecutionLockStatusQueryKey() }),
    ]);

  const reconcile = useReconcileAdminExecutionLock({
    mutation: {
      onSuccess: ({ data: result }) => {
        if (result.locked) {
          toast.info(
            `Execution lock of ${result.project_id} is still held with ` +
              `${result.remaining_claim_count} claim(s) remaining`,
          );
        } else {
          toast.success(`Execution lock of ${result.project_id} released by reconciliation`);
        }
      },
      onError: (error) => toast.error(getApiErrorMessage(error, "Failed to reconcile the lock")),
      onSettled: invalidateLocks,
    },
  });

  const forceRelease = useForceReleaseAdminExecutionLock({
    mutation: {
      onSuccess: ({ data: result }) => {
        const closed = result.closed_execution_ids?.length ?? 0;
        const cancelled = result.cancelled_flow_run_ids?.length ?? 0;
        const warnings = result.warnings ?? [];
        const summary = `${closed} execution(s) failed, ${cancelled} flow run(s) cancelled`;
        const details =
          warnings.length > 0 ? { description: warnings.join("\n"), duration: 15000 } : undefined;
        if (!result.released) {
          toast.error(`Execution lock of ${result.project_id} is still held (${summary})`, details);
        } else if (details !== undefined) {
          toast.warning(`Lock released with warnings (${summary})`, details);
        } else {
          toast.success(`Execution lock of ${result.project_id} released (${summary})`);
        }
        setReleaseTarget(null);
      },
      onError: (error) =>
        toast.error(getApiErrorMessage(error, "Failed to force-release the lock")),
      onSettled: invalidateLocks,
    },
  });

  const confirmRelease = () => {
    if (releaseTarget === null) return;
    forceRelease.mutate({
      projectId: releaseTarget.projectId,
      data: { execution_id: releaseTarget.executionId },
    });
  };

  return (
    <section className="card card-border bg-base-100" aria-labelledby="execution-locks-title">
      <div className="card-body gap-5 p-5 sm:p-6">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 id="execution-locks-title" className="card-title">
              Execution locks
            </h2>
            <p className="mt-1 text-sm text-base-content/60">
              Projects whose execution lock is held. Reconcile first; force release only a lock left
              by a run that is no longer active.
            </p>
          </div>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => void refetch()}
            disabled={isFetching}
          >
            <RefreshCw data-icon="inline-start" aria-hidden="true" />
            Refresh
          </button>
        </div>

        {isLoading ? (
          <div className="flex h-28 items-center justify-center">
            <span className="loading loading-spinner loading-md" aria-label="Loading locks" />
          </div>
        ) : isError ? (
          <div role="alert" className="alert alert-error alert-soft">
            <span>Failed to load execution locks</span>
          </div>
        ) : locks.length === 0 ? (
          <p className="rounded-box border border-base-300 p-4 text-sm text-base-content/60">
            No execution locks are held
          </p>
        ) : (
          <ul className="space-y-4">
            {locks.map((lock) => (
              <LockItem
                key={lock.project_id}
                lock={lock}
                busy={reconcile.isPending || forceRelease.isPending}
                onReconcile={() => reconcile.mutate({ projectId: lock.project_id })}
                onRelease={(executionId) =>
                  setReleaseTarget({
                    projectId: lock.project_id,
                    projectLabel: projectLabel(lock),
                    executionId,
                  })
                }
              />
            ))}
          </ul>
        )}
      </div>

      {releaseTarget !== null && (
        <ForceReleaseDialog
          target={releaseTarget}
          isLoading={forceRelease.isPending}
          onClose={() => setReleaseTarget(null)}
          onConfirm={confirmRelease}
        />
      )}
    </section>
  );
}

type LockItemProps = {
  lock: AdminExecutionLockItem;
  busy: boolean;
  onReconcile: () => void;
  onRelease: (executionId: string | null) => void;
};

function LockItem({ lock, busy, onReconcile, onRelease }: LockItemProps) {
  const label = projectLabel(lock);
  const claims = lock.claims ?? [];
  const openExecutions = lock.open_executions ?? [];

  return (
    <li className="rounded-box border border-base-300 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-sm font-medium">{label}</h3>
          <p className="text-xs text-base-content/60">
            <span className="font-mono">{lock.project_id}</span>
            {" · "}
            {lock.locked ? "Locked" : "Unlocked with claims"}
            {" · updated "}
            {formatDateTime(lock.updated_at)}
            {lock.execution_id ? (
              <>
                {" · owner "}
                <span className="font-mono">{lock.execution_id}</span>
              </>
            ) : null}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="button" className="btn btn-sm" onClick={onReconcile} disabled={busy}>
            <ListChecks data-icon="inline-start" aria-hidden="true" />
            Reconcile
          </button>
          <button
            type="button"
            className="btn btn-sm btn-error btn-outline"
            onClick={() => onRelease(null)}
            disabled={busy}
            aria-label={`Force release the execution lock of ${label}`}
          >
            <Unlock data-icon="inline-start" aria-hidden="true" />
            Force release
          </button>
        </div>
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <div>
          <h4 className="text-xs font-medium text-base-content/60">Claims</h4>
          {claims.length === 0 ? (
            <p className="mt-1 text-sm text-base-content/60">
              No claims; the lock reserves the whole project
            </p>
          ) : (
            <ul className="mt-1 divide-y divide-base-300">
              {claims.map((claim, index) => (
                <li
                  key={`${claim.execution_id ?? "none"}-${claim.chip_id}-${index}`}
                  className="flex flex-wrap items-center justify-between gap-2 py-2"
                >
                  <div className="min-w-0 text-sm">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono break-all">{claim.execution_id ?? "-"}</span>
                      {claim.exclusive ? (
                        <span className="badge badge-warning badge-sm">Exclusive</span>
                      ) : null}
                    </div>
                    <div className="text-xs text-base-content/60">
                      {claim.chip_id || "Any chip"}
                      {(claim.resources ?? []).length > 0
                        ? ` · ${(claim.resources ?? []).join(", ")}`
                        : ""}
                      {" · claimed "}
                      {formatDateTime(claim.claimed_at)}
                    </div>
                  </div>
                  {claim.execution_id ? (
                    <button
                      type="button"
                      className="btn btn-ghost btn-xs"
                      onClick={() => onRelease(claim.execution_id ?? null)}
                      disabled={busy}
                      aria-label={`Release claim ${claim.execution_id}`}
                    >
                      <Unlock data-icon="inline-start" aria-hidden="true" />
                      Release
                    </button>
                  ) : null}
                </li>
              ))}
            </ul>
          )}
        </div>

        <div>
          <h4 className="text-xs font-medium text-base-content/60">Open executions</h4>
          {openExecutions.length === 0 ? (
            <p className="mt-1 text-sm text-base-content/60">No open executions</p>
          ) : (
            <ul className="mt-1 divide-y divide-base-300">
              {openExecutions.map((execution) => (
                <li key={execution.execution_id} className="py-2 text-sm">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{execution.name}</span>
                    <span
                      className={`badge badge-sm ${STATUS_BADGE[execution.status] ?? "badge-ghost"}`}
                    >
                      {execution.status}
                    </span>
                  </div>
                  <div className="text-xs text-base-content/60">
                    <span className="font-mono break-all">{execution.execution_id}</span>
                    {" · flow run "}
                    <span className="font-mono break-all">{execution.flow_run_id ?? "-"}</span>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </li>
  );
}

type ForceReleaseDialogProps = {
  target: ReleaseTarget;
  isLoading: boolean;
  onClose: () => void;
  onConfirm: () => void;
};

function ForceReleaseDialog({ target, isLoading, onClose, onConfirm }: ForceReleaseDialogProps) {
  return (
    <Dialog open onOpenChange={(open) => !open && !isLoading && onClose()}>
      <DialogContent>
        <DialogTitle>Force release execution lock</DialogTitle>
        <DialogDescription className="py-4">
          {target.executionId === null ? (
            <>
              Release every claim on <span className="font-medium">{target.projectLabel}</span>?
            </>
          ) : (
            <>
              Release claim <span className="font-mono">{target.executionId}</span> on{" "}
              <span className="font-medium">{target.projectLabel}</span>?
            </>
          )}
        </DialogDescription>
        <ul className="list-disc space-y-1 pl-5 text-sm text-base-content/70">
          <li>QDash asks Prefect to cancel the active flow runs, on a best-effort basis.</li>
          <li>Open executions and their tasks are marked failed.</li>
          <li>The lock claims are cleared so new executions can start.</li>
        </ul>
        <div role="alert" className="alert alert-warning alert-soft mt-4">
          <TriangleAlert aria-hidden="true" className="size-4 shrink-0" />
          <span className="text-sm">
            If hardware control is still physically running, releasing the lock can let another
            execution overlap it.
          </span>
        </div>
        <div className="modal-action">
          <button type="button" className="btn" onClick={onClose} disabled={isLoading}>
            Cancel
          </button>
          <button type="button" className="btn btn-error" onClick={onConfirm} disabled={isLoading}>
            {isLoading ? (
              <span className="loading loading-spinner loading-sm" aria-label="Releasing" />
            ) : (
              "Force release"
            )}
          </button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
