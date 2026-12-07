"use client";

import Link from "next/link";
import { type KeyboardEvent, useMemo, useRef, useState } from "react";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, ArchiveRestore, Plus, RotateCcw, Trash2, X } from "lucide-react";

import { deleteFlow, listFlows } from "@/client/flow/flow";
import { ArchiveFlowsDialog } from "@/components/features/workflow/ArchiveFlowsDialog";
import {
  FlowFolderSection,
  type FlowSelection,
} from "@/components/features/workflow/FlowFolderTree";
import { FlowSchedulesSection } from "@/components/features/workflow/FlowSchedulesSection";
import { useFlowArchiveBatch } from "@/components/features/workflow/useFlowArchiveBatch";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageContainer } from "@/components/ui/PageContainer";
import { PageHeader } from "@/components/ui/PageHeader";
import { WorkflowListPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";
import { workflowCount } from "@/lib/flowArchive";
import { deleteFlowsSequentially, type FlowDeletionFailure } from "@/lib/flowDeletion";
import { groupFlowsByCreator } from "@/lib/flowFolders";

type FlowView = "active" | "archived";

const VIEWS: readonly FlowView[] = ["active", "archived"];

/** The tab a roving-focus key moves to from `current`, or undefined for any other key. */
function tabForKey(key: string, current: FlowView): FlowView | undefined {
  const index = VIEWS.indexOf(current);
  switch (key) {
    case "ArrowRight":
      return VIEWS[(index + 1) % VIEWS.length];
    case "ArrowLeft":
      return VIEWS[(index - 1 + VIEWS.length) % VIEWS.length];
    case "Home":
      return VIEWS[0];
    case "End":
      return VIEWS[VIEWS.length - 1];
    default:
      return undefined;
  }
}

const VIEW_LABEL: Record<FlowView, string> = { active: "Active", archived: "Archived" };

export function WorkflowPageContent() {
  const { username } = useAuth();
  const { canEdit } = useProject();
  const toast = useToast();
  const queryClient = useQueryClient();
  // Both tabs come from one list; archived flows are filtered here, not on the server.
  const { data, isLoading, error } = useQuery({
    queryKey: ["flows", { include_archived: true }],
    queryFn: () => listFlows({ include_archived: true }),
  });

  const [view, setView] = useState<FlowView>("active");
  const tabRefs = useRef<Partial<Record<FlowView, HTMLButtonElement | null>>>({});
  const [selected, setSelected] = useState<ReadonlySet<string>>(() => new Set());
  // Flows waiting for confirmation in the archive dialog.
  const [archiveTargets, setArchiveTargets] = useState<string[] | null>(null);
  const archiveBatch = useFlowArchiveBatch({
    onDone: (changed) => {
      setArchiveTargets(null);
      setSelected((current) => {
        const next = new Set(current);
        for (const name of changed) next.delete(name);
        return next;
      });
    },
  });
  // Flows waiting for confirmation in the delete dialog.
  const [confirmTargets, setConfirmTargets] = useState<string[] | null>(null);
  const [progress, setProgress] = useState(0);
  const [failures, setFailures] = useState<FlowDeletionFailure[]>([]);

  const deleteMutation = useMutation({
    mutationFn: (names: string[]) => {
      setProgress(0);
      return deleteFlowsSequentially(names, (name) => deleteFlow(name), setProgress);
    },
    onSuccess: async ({ deleted, failed }, names) => {
      // Earlier failures outside this attempt stay listed; this attempt's outcome replaces its own.
      setFailures((current) => [
        ...current.filter((failure) => !names.includes(failure.name)),
        ...failed,
      ]);
      // Deleted flows leave the selection; flows that failed stay selected for a retry.
      setSelected((current) => {
        const next = new Set(current);
        for (const name of deleted) next.delete(name);
        return next;
      });
      setConfirmTargets(null);
      for (const name of deleted) {
        queryClient.removeQueries({ queryKey: ["flow", name] });
      }
      if (deleted.length > 0) {
        toast.success(
          deleted.length === 1 && names.length === 1
            ? `Deleted ${deleted[0]}`
            : `Deleted ${workflowCount(deleted.length)}`,
        );
      }
      if (failed.length > 0) {
        toast.error(`Failed to delete ${failed.length} of ${workflowCount(names.length)}`);
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["flows"] }),
        queryClient.invalidateQueries({ queryKey: ["flow-schedules"] }),
      ]);
    },
  });
  const deleting = deleteMutation.isPending;
  const busy = deleting || archiveBatch.pending !== undefined;

  const allFlows = useMemo(() => data?.data?.flows ?? [], [data]);
  const archivedCount = allFlows.filter((flow) => flow.is_archived === true).length;
  const flows = useMemo(
    () => allFlows.filter((flow) => (flow.is_archived === true) === (view === "archived")),
    [allFlows, view],
  );
  const flowNames = useMemo(() => flows.map((flow) => flow.name), [flows]);
  // Only flows still listed count as selected, so a flow removed elsewhere drops out.
  const selectedNames = useMemo(
    () => flowNames.filter((name) => selected.has(name)),
    [flowNames, selected],
  );

  if (isLoading) {
    return <WorkflowListPageSkeleton />;
  }

  if (error) {
    return (
      <PageContainer>
        <div className="alert alert-error">
          <span>Failed to load flows: {(error as Error)?.message}</span>
        </div>
      </PageContainer>
    );
  }

  const tagCount = new Set(flows.flatMap((flow) => flow.tags || [])).size;
  const folders = groupFlowsByCreator(flows, username);

  const selection: FlowSelection | undefined = canEdit
    ? {
        selected,
        disabled: busy,
        onToggle: (name) =>
          setSelected((current) => {
            const next = new Set(current);
            if (next.has(name)) next.delete(name);
            else next.add(name);
            return next;
          }),
        onSetMany: (names, select) =>
          setSelected((current) => {
            const next = new Set(current);
            for (const name of names) {
              if (select) next.add(name);
              else next.delete(name);
            }
            return next;
          }),
        onDelete: (name) => setConfirmTargets([name]),
        onArchive: (name) => setArchiveTargets([name]),
        onRestore: (name) => archiveBatch.restore([name]),
      }
    : undefined;

  const switchView = (next: FlowView) => {
    if (next === view) return;
    setView(next);
    setSelected(new Set());
  };
  const onTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>, tab: FlowView) => {
    const next = tabForKey(event.key, tab);
    if (next === undefined) return;
    event.preventDefault();
    switchView(next);
    tabRefs.current[next]?.focus();
  };
  const viewCounts: Record<FlowView, number> = {
    active: allFlows.length - archivedCount,
    archived: archivedCount,
  };

  const closeConfirm = () => {
    if (!deleting) setConfirmTargets(null);
  };

  return (
    <PageContainer maxWidth>
      <PageHeader
        title="Workflow"
        description="Flow definitions shared by this project"
        actions={
          <Link href="/workflow/new" className="btn btn-primary">
            <Plus data-icon="inline-start" />
            New Flow
          </Link>
        }
      />

      {allFlows.length > 0 && (
        <div role="tablist" aria-label="Workflow status" className="tabs tabs-box mb-4 w-fit">
          {VIEWS.map((tab) => (
            <button
              key={tab}
              ref={(element) => {
                tabRefs.current[tab] = element;
              }}
              type="button"
              role="tab"
              id={`workflow-tab-${tab}`}
              aria-selected={view === tab}
              aria-controls="workflow-tabpanel"
              tabIndex={view === tab ? 0 : -1}
              className={`tab gap-2 ${view === tab ? "tab-active" : ""}`}
              disabled={busy}
              onClick={() => switchView(tab)}
              onKeyDown={(event) => onTabKeyDown(event, tab)}
            >
              {VIEW_LABEL[tab]}
              <span className="badge badge-sm badge-ghost">{viewCounts[tab]}</span>
            </button>
          ))}
        </div>
      )}

      {flows.length > 0 && (
        <div className="mb-6 grid grid-cols-1 gap-3 sm:grid-cols-3 sm:gap-4">
          <div className="stat bg-base-200 rounded-box p-4">
            <div className="stat-title text-sm">
              {view === "archived" ? "Archived workflows" : "Workflows"}
            </div>
            <div className="stat-value">{flows.length}</div>
            <div className="stat-desc text-xs">
              {view === "archived" ? "Read-only until restored" : "Active in this project"}
            </div>
          </div>
          <div className="stat bg-base-200 rounded-box p-4">
            <div className="stat-title text-sm">Creators</div>
            <div className="stat-value">{folders.length}</div>
            <div className="stat-desc text-xs">Distinct authors</div>
          </div>
          <div className="stat bg-base-200 rounded-box p-4">
            <div className="stat-title text-sm">Tags</div>
            <div className="stat-value">{tagCount}</div>
            <div className="stat-desc text-xs">Unique labels in use</div>
          </div>
        </div>
      )}

      {allFlows.length === 0 ? (
        <div className="card bg-base-200 shadow-sm">
          <div className="card-body">
            <EmptyState
              title="No flows yet"
              description="Create a project workflow to start running shared calibrations."
              emoji="rocket"
              size="lg"
              action={
                <Link href="/workflow/new" className="btn btn-primary">
                  <Plus data-icon="inline-start" />
                  Create Flow
                </Link>
              }
            />
          </div>
        </div>
      ) : (
        <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_360px]">
          <div
            role="tabpanel"
            id="workflow-tabpanel"
            aria-labelledby={`workflow-tab-${view}`}
            className="min-w-0 space-y-4"
          >
            {flows.length === 0 && (
              <div className="card bg-base-200 shadow-sm">
                <div className="card-body">
                  <EmptyState
                    title={view === "archived" ? "No archived workflows" : "No active workflows"}
                    description={
                      view === "archived"
                        ? "Workflows you archive appear here, read-only, until you restore them."
                        : "Every workflow in this project is archived. Restore one from the Archived tab or create a new flow."
                    }
                    size="md"
                  />
                </div>
              </div>
            )}

            {canEdit && flows.length > 0 && (
              <div className="flex flex-wrap items-center gap-2 rounded-box bg-base-200 px-4 py-3 sm:px-6">
                <span className="text-sm text-base-content/70" aria-live="polite">
                  {selectedNames.length} selected
                </span>
                <div className="ml-auto flex items-center gap-2">
                  {selectedNames.length > 0 && (
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      disabled={busy}
                      onClick={() => setSelected(new Set())}
                    >
                      <X data-icon="inline-start" />
                      Clear
                    </button>
                  )}
                  {view === "active" ? (
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={busy || selectedNames.length === 0}
                      onClick={() => setArchiveTargets(selectedNames)}
                    >
                      <Archive data-icon="inline-start" />
                      Archive selected
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={busy || selectedNames.length === 0}
                      onClick={() => archiveBatch.restore(selectedNames)}
                    >
                      {archiveBatch.pending?.archived === false ? (
                        <span
                          data-icon="inline-start"
                          className="loading loading-spinner loading-xs"
                        />
                      ) : (
                        <ArchiveRestore data-icon="inline-start" />
                      )}
                      Restore selected
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn-error btn-sm"
                    disabled={busy || selectedNames.length === 0}
                    onClick={() => setConfirmTargets(selectedNames)}
                  >
                    <Trash2 data-icon="inline-start" />
                    Delete selected
                  </button>
                </div>
              </div>
            )}

            {failures.length > 0 && (
              <div role="alert" className="alert alert-error alert-vertical sm:alert-horizontal">
                <div className="min-w-0">
                  <p className="text-sm font-medium">
                    Could not delete {workflowCount(failures.length)}
                  </p>
                  <ul className="mt-1 space-y-0.5 text-xs">
                    {failures.map((failure) => (
                      <li key={failure.name} className="break-words">
                        <span className="font-medium">{failure.name}</span>: {failure.message}
                      </li>
                    ))}
                  </ul>
                </div>
                <div className="flex gap-2">
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy}
                    onClick={() =>
                      setConfirmTargets(
                        failures
                          .map((failure) => failure.name)
                          .filter((name) => allFlows.some((flow) => flow.name === name)),
                      )
                    }
                  >
                    <RotateCcw data-icon="inline-start" />
                    Retry
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    disabled={deleting}
                    onClick={() => setFailures([])}
                  >
                    Dismiss
                  </button>
                </div>
              </div>
            )}

            {folders.map((folder) => (
              <FlowFolderSection key={folder.creator} folder={folder} selection={selection} />
            ))}
          </div>
          <FlowSchedulesSection />
        </div>
      )}

      {archiveTargets && (
        <ArchiveFlowsDialog
          names={archiveTargets}
          pending={archiveBatch.pending?.archived === true}
          progress={archiveBatch.progress}
          onCancel={() => setArchiveTargets(null)}
          onConfirm={() => archiveBatch.archive(archiveTargets)}
        />
      )}

      {confirmTargets && (
        <Dialog open onOpenChange={(open) => !open && closeConfirm()}>
          <DialogContent className="max-w-md">
            <DialogTitle>
              {confirmTargets.length === 1
                ? "Delete workflow"
                : `Delete ${workflowCount(confirmTargets.length)}`}
            </DialogTitle>
            <DialogDescription className="mt-2 text-sm text-base-content/70">
              Deleting a workflow removes its source file and saved definition. Removal of its
              Prefect deployment and schedules is also attempted; if that fails, schedules may
              remain active. Past executions are kept. This cannot be undone.
            </DialogDescription>
            <ul
              className="mt-3 max-h-48 space-y-1 overflow-y-auto rounded-box bg-base-200 p-3 text-sm"
              aria-label="Workflows to delete"
            >
              {confirmTargets.map((name) => (
                <li key={name} className="truncate font-medium">
                  {name}
                </li>
              ))}
            </ul>
            {deleting && confirmTargets.length > 1 && (
              <p className="mt-3 text-xs text-base-content/70" aria-live="polite">
                Processed {progress} of {confirmTargets.length}…
              </p>
            )}
            <div className="modal-action">
              <button
                type="button"
                className="btn btn-ghost"
                onClick={closeConfirm}
                disabled={deleting}
              >
                Cancel
              </button>
              <button
                type="button"
                className="btn btn-error"
                onClick={() => deleteMutation.mutate(confirmTargets)}
                disabled={deleting || confirmTargets.length === 0}
              >
                {deleting && (
                  <span data-icon="inline-start" className="loading loading-spinner loading-xs" />
                )}
                {confirmTargets.length === 1
                  ? "Delete"
                  : `Delete ${workflowCount(confirmTargets.length)}`}
              </button>
            </div>
          </DialogContent>
        </Dialog>
      )}
    </PageContainer>
  );
}
