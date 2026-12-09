"use client";

import {
  Archive,
  ArchiveRestore,
  ArrowLeft,
  CircleHelp,
  Clock,
  PanelLeft,
  Pencil,
  Play,
  Plus,
  Save,
  Settings,
  StopCircle,
  Trash2,
} from "lucide-react";

import { CopyLinkButton } from "@/components/ui/CopyLinkButton";
import { ARCHIVED_READ_ONLY_REASON } from "@/lib/flowArchive";
import { formatDateTime } from "@/lib/utils/datetime";

/** The editor actions on the active pane's workflow, shared by the header and the mobile menu. */
export interface WorkflowEditorActionsProps {
  ready: boolean;
  isEditorLocked: boolean;
  isSaving: boolean;
  isDeleting: boolean;
  isExecuting: boolean;
  isCancelling: boolean;
  canCancel: boolean;
  /** Why Execute is unavailable, or null when the workflow can run. */
  executeDisabledReason: string | null | undefined;
  onOpenExecutionHelp: () => void;
  onOpenProperties: () => void;
  onToggleLock: () => void;
  onExecute: () => void;
  onCancel: () => void;
  onDelete: () => void;
  onSave: () => void;
  /** The active pane's workflow is archived, so it is read-only until restored. */
  isArchived: boolean;
  /** The user may archive and restore workflows; the actions are hidden otherwise. */
  canArchive: boolean;
  isArchiving: boolean;
  /** Why Archive is unavailable, or null when the workflow can be archived. */
  archiveDisabledReason: string | null;
  onArchive: () => void;
  onRestore: () => void;
}

/** Archive for an active workflow, Restore for an archived one. */
function ArchiveToggleButton({
  ready,
  isArchived,
  isArchiving,
  archiveDisabledReason,
  onArchive,
  onRestore,
}: Pick<
  WorkflowEditorActionsProps,
  "ready" | "isArchived" | "isArchiving" | "archiveDisabledReason" | "onArchive" | "onRestore"
>) {
  const disabled = !ready || isArchiving || (!isArchived && archiveDisabledReason !== null);
  return (
    <button
      type="button"
      onClick={isArchived ? onRestore : onArchive}
      className="btn btn-sm btn-ghost"
      disabled={disabled}
      title={
        isArchived ? "Restore this workflow" : (archiveDisabledReason ?? "Archive this workflow")
      }
    >
      {isArchiving ? (
        <span data-icon="inline-start" className="loading loading-spinner loading-xs"></span>
      ) : isArchived ? (
        <ArchiveRestore data-icon="inline-start" />
      ) : (
        <Archive data-icon="inline-start" />
      )}
      <span>{isArchived ? "Restore" : "Archive"}</span>
    </button>
  );
}

/** Says the active pane's workflow is archived and read-only, with Restore for editors. */
export function ArchivedFlowBanner({
  archivedAt,
  canRestore,
  isRestoring,
  onRestore,
}: {
  archivedAt: string | null | undefined;
  canRestore: boolean;
  isRestoring: boolean;
  onRestore: () => void;
}) {
  return (
    <div role="status" className="alert alert-warning alert-soft mx-4 mt-2 gap-2 px-3 py-2">
      <Archive size={16} className="shrink-0" aria-hidden="true" />
      <span className="min-w-0 text-sm">
        This workflow is archived and read-only.
        {archivedAt && (
          <span className="text-base-content/70"> Archived {formatDateTime(archivedAt)}.</span>
        )}
      </span>
      {canRestore && (
        <button type="button" className="btn btn-sm" onClick={onRestore} disabled={isRestoring}>
          {isRestoring ? (
            <span data-icon="inline-start" className="loading loading-spinner loading-xs"></span>
          ) : (
            <ArchiveRestore data-icon="inline-start" />
          )}
          Restore
        </button>
      )}
    </div>
  );
}

interface WorkflowEditorHeaderProps extends WorkflowEditorActionsProps {
  name: string;
  isSidebarVisible: boolean;
  /** The active pane's label in split view, or null outside it. */
  splitPaneLabel: string | null;
  activeScheduleCount: number;
  updatedAt: string | null | undefined;
  onToggleSidebar: () => void;
  onLeave: () => void;
}

/** The editor's header: the active pane's workflow and, on larger screens, its actions. */
export function WorkflowEditorHeader({
  name,
  isSidebarVisible,
  splitPaneLabel,
  activeScheduleCount,
  updatedAt,
  onToggleSidebar,
  onLeave,
  ...actions
}: WorkflowEditorHeaderProps) {
  const {
    ready,
    isEditorLocked,
    isSaving,
    isDeleting,
    isExecuting,
    isCancelling,
    canCancel,
    executeDisabledReason,
    isArchived,
  } = actions;
  return (
    <div className="flex flex-col sm:flex-row sm:items-center justify-between px-2 sm:px-4 py-2 bg-base-200 border-b border-base-300 gap-2">
      <div className="flex items-center gap-2 sm:gap-4 min-w-0">
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onToggleSidebar();
          }}
          className="btn btn-sm btn-ghost max-sm:hidden"
          title={isSidebarVisible ? "Hide sidebar" : "Show sidebar"}
          aria-label={isSidebarVisible ? "Hide sidebar" : "Show sidebar"}
        >
          <PanelLeft size={16} />
        </button>
        <button
          type="button"
          onClick={onLeave}
          className="btn btn-sm btn-ghost"
          disabled={isSaving || isDeleting}
          aria-label="Back to workflows"
        >
          <ArrowLeft size={16} />
        </button>
        <div className="flex items-center gap-2 min-w-0">
          <span className="text-sm text-base-content/50">●</span>
          <span className="text-sm font-medium text-base-content truncate">
            {name ? `${name}.py` : "No workflow"}
          </span>
          {splitPaneLabel && (
            <span className="badge badge-sm badge-ghost">{splitPaneLabel} pane</span>
          )}
          {isArchived && (
            <span className="badge badge-sm badge-warning gap-1">
              <Archive size={12} aria-hidden="true" />
              Archived
            </span>
          )}
          {activeScheduleCount > 0 && (
            <span
              className="badge badge-sm badge-info gap-1"
              title={`${activeScheduleCount} active schedule(s)`}
            >
              <Clock size={12} />
              {activeScheduleCount}
            </span>
          )}
        </div>
        {ready && updatedAt && (
          <span className="text-xs text-base-content/50 hidden lg:inline">
            Updated: {formatDateTime(updatedAt)}
          </span>
        )}
      </div>
      {/* Desktop action buttons - hidden on mobile, use FAB instead */}
      <div className="hidden sm:flex items-center gap-2 flex-shrink-0">
        <button
          type="button"
          onClick={actions.onOpenExecutionHelp}
          className="btn btn-sm btn-ghost"
          title="Execution help"
          aria-label="Execution help"
        >
          <CircleHelp data-icon="inline-start" />
          <span className="hidden md:inline">Execution help</span>
        </button>
        <CopyLinkButton />
        <button
          type="button"
          onClick={actions.onOpenProperties}
          className="btn btn-sm btn-ghost"
          disabled={!ready}
          title="Properties"
          aria-label="Properties"
        >
          <Settings size={16} />
        </button>
        <button
          onClick={actions.onToggleLock}
          className={`btn btn-sm ${isEditorLocked ? "btn-outline" : "btn-warning"}`}
          disabled={isArchived}
          title={
            isArchived
              ? ARCHIVED_READ_ONLY_REASON
              : isEditorLocked
                ? "Click to edit"
                : "Currently editing"
          }
        >
          <Pencil data-icon="inline-start" />
          <span>{isEditorLocked ? "Edit" : "Editing"}</span>
        </button>
        <button
          onClick={actions.onExecute}
          className="btn btn-sm btn-success"
          data-coachmark="flow-execute"
          data-coachmark-ready={executeDisabledReason ? undefined : "true"}
          disabled={Boolean(executeDisabledReason)}
          aria-describedby={executeDisabledReason ? "flow-execution-availability" : undefined}
          title={executeDisabledReason ?? "Execute Flow"}
        >
          {isExecuting ? (
            <span data-icon="inline-start" className="loading loading-spinner loading-xs"></span>
          ) : (
            <Play data-icon="inline-start" />
          )}
          <span>Execute</span>
        </button>
        {canCancel && (
          <button
            onClick={actions.onCancel}
            className="btn btn-sm btn-error btn-outline"
            disabled={isCancelling}
            title="Cancel the running execution"
          >
            {isCancelling ? (
              <span data-icon="inline-start" className="loading loading-spinner loading-xs"></span>
            ) : (
              <StopCircle data-icon="inline-start" />
            )}
            <span>Cancel</span>
          </button>
        )}
        {actions.canArchive && <ArchiveToggleButton {...actions} />}
        <button
          onClick={actions.onDelete}
          className="btn btn-sm btn-error"
          disabled={isSaving || isDeleting || !ready}
        >
          <Trash2 data-icon="inline-start" />
          <span>Delete</span>
        </button>
        <button
          onClick={actions.onSave}
          className={`btn btn-sm ${isEditorLocked ? "btn-outline" : "btn-success"}`}
          disabled={isSaving || isDeleting || isEditorLocked || !ready}
          title={isArchived ? ARCHIVED_READ_ONLY_REASON : undefined}
        >
          {isSaving ? (
            <span data-icon="inline-start" className="loading loading-spinner loading-xs"></span>
          ) : (
            <Save data-icon="inline-start" />
          )}
          <span>Save</span>
        </button>
      </div>
    </div>
  );
}

/** The header's actions as a speed dial, shown on mobile only. */
export function WorkflowEditorMobileActions({
  ready,
  isEditorLocked,
  isSaving,
  isDeleting,
  isExecuting,
  isCancelling,
  canCancel,
  executeDisabledReason,
  onOpenExecutionHelp,
  onOpenProperties,
  onToggleLock,
  onExecute,
  onCancel,
  onDelete,
  onSave,
  isArchived,
  canArchive,
  isArchiving,
  archiveDisabledReason,
  onArchive,
  onRestore,
}: WorkflowEditorActionsProps) {
  return (
    <div className="fab fixed bottom-[calc(6rem+env(safe-area-inset-bottom))] right-4 z-30 sm:hidden">
      <div
        tabIndex={0}
        role="button"
        aria-label="Flow actions"
        className="btn btn-circle btn-primary shadow-lg"
      >
        <Plus size={20} />
      </div>
      {/* Execution Help Button */}
      <div className="flex items-center gap-2">
        <span className="text-sm font-medium bg-base-100 px-2 py-1 rounded shadow">
          Execution help
        </span>
        <button
          type="button"
          onClick={onOpenExecutionHelp}
          className="btn btn-circle btn-outline bg-base-100 shadow-lg"
          aria-label="Execution help"
        >
          <CircleHelp size={20} />
        </button>
      </div>
      {/* Properties Button */}
      <div className="flex items-center gap-2">
        <span className="text-sm font-medium bg-base-100 px-2 py-1 rounded shadow">Properties</span>
        <button
          onClick={onOpenProperties}
          className="btn btn-circle btn-outline bg-base-100 shadow-lg"
          aria-label="Properties"
        >
          <Settings size={20} />
        </button>
      </div>
      {/* Editor Lock Toggle Button */}
      <div className="flex items-center gap-2">
        <span className="text-sm font-medium bg-base-100 px-2 py-1 rounded shadow">
          {isEditorLocked ? "Edit" : "Editing"}
        </span>
        <button
          onClick={onToggleLock}
          className={`btn btn-circle shadow-lg ${isEditorLocked ? "btn-outline bg-base-100" : "btn-warning"}`}
          aria-label={isEditorLocked ? "Edit" : "Editing"}
          disabled={isArchived}
        >
          <Pencil size={20} />
        </button>
      </div>
      {/* Execute Button */}
      <div className="flex items-center gap-2">
        <span className="text-sm font-medium bg-base-100 px-2 py-1 rounded shadow">Execute</span>
        <button
          onClick={onExecute}
          className="btn btn-circle btn-success shadow-lg"
          aria-label="Execute"
          data-coachmark="flow-execute"
          data-coachmark-ready={executeDisabledReason ? undefined : "true"}
          disabled={Boolean(executeDisabledReason)}
          aria-describedby={executeDisabledReason ? "flow-execution-availability" : undefined}
        >
          {isExecuting ? (
            <span className="loading loading-spinner loading-sm"></span>
          ) : (
            <Play size={20} />
          )}
        </button>
      </div>
      {/* Cancel Button (mobile) */}
      {canCancel && (
        <div className="flex items-center gap-2">
          <span className="text-sm font-medium bg-base-100 px-2 py-1 rounded shadow">Cancel</span>
          <button
            onClick={onCancel}
            className="btn btn-circle btn-error btn-outline shadow-lg"
            aria-label="Cancel"
            disabled={isCancelling}
          >
            {isCancelling ? (
              <span className="loading loading-spinner loading-sm"></span>
            ) : (
              <StopCircle size={20} />
            )}
          </button>
        </div>
      )}
      {/* Save Button */}
      <div className="flex items-center gap-2">
        <span className="text-sm font-medium bg-base-100 px-2 py-1 rounded shadow">Save</span>
        <button
          onClick={onSave}
          className={`btn btn-circle shadow-lg ${isEditorLocked ? "btn-outline bg-base-100" : "btn-success"}`}
          aria-label="Save"
          disabled={isSaving || isDeleting || isEditorLocked || !ready}
        >
          {isSaving ? (
            <span className="loading loading-spinner loading-sm"></span>
          ) : (
            <Save size={20} />
          )}
        </button>
      </div>
      {canArchive && (
        <div className="flex items-center gap-2">
          <span className="text-sm font-medium bg-base-100 px-2 py-1 rounded shadow">
            {isArchived ? "Restore" : "Archive"}
          </span>
          <button
            onClick={isArchived ? onRestore : onArchive}
            className="btn btn-circle btn-outline bg-base-100 shadow-lg"
            aria-label={isArchived ? "Restore" : "Archive"}
            disabled={!ready || isArchiving || (!isArchived && archiveDisabledReason !== null)}
          >
            {isArchived ? <ArchiveRestore size={20} /> : <Archive size={20} />}
          </button>
        </div>
      )}
      {/* Delete Button */}
      <div className="flex items-center gap-2">
        <span className="text-sm font-medium bg-base-100 px-2 py-1 rounded shadow">Delete</span>
        <button
          onClick={onDelete}
          className="btn btn-circle btn-error shadow-lg"
          aria-label="Delete"
          disabled={isSaving || isDeleting || !ready}
        >
          <Trash2 size={20} />
        </button>
      </div>
    </div>
  );
}
