"use client";

import { AppLink } from "@/components/ui/AppLink";

import {
  ArrowLeft,
  Bot,
  Copy,
  EllipsisVertical,
  Lock,
  Pencil,
  Settings,
  Trash2,
  Users,
} from "lucide-react";

import type { DashboardResponse } from "@/schemas";
import { CopyLinkButton } from "@/components/ui/CopyLinkButton";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/DropdownMenu";
import { VisibilityLabel } from "@/components/ui/VisibilityLabel";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/datetime";

import type { NewDashboardMeta } from "./dashboardDraft";

interface DashboardViewActionsProps {
  canEdit: boolean;
  mayEdit: boolean;
  editing: boolean;
  shared: boolean;
  busy: boolean;
  duplicatePending: boolean;
  openAgent: (() => void) | null;
  onDuplicate: () => void;
  onStartEditing: () => void;
  onToggleSharing: () => void;
  onOpenSettings: () => void;
  onRequestDelete: () => void;
}

/**
 * Copy link and Duplicate stay visible for everyone they apply to; the owner-only
 * sharing, settings and delete actions sit behind one overflow menu next to Edit.
 */
function DashboardViewActions({
  canEdit,
  mayEdit,
  editing,
  shared,
  busy,
  duplicatePending,
  openAgent,
  onDuplicate,
  onStartEditing,
  onToggleSharing,
  onOpenSettings,
  onRequestDelete,
}: DashboardViewActionsProps) {
  return (
    <>
      <CopyLinkButton />
      {canEdit && (
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={onDuplicate}
          disabled={duplicatePending}
        >
          {duplicatePending ? (
            <span data-icon="inline-start" className="loading loading-spinner loading-xs" />
          ) : (
            <Copy data-icon="inline-start" aria-hidden="true" />
          )}
          Duplicate
        </button>
      )}
      {mayEdit && openAgent && (
        <button type="button" className="btn btn-ghost btn-sm" onClick={openAgent}>
          <Bot data-icon="inline-start" aria-hidden="true" />
          Edit with Agent
        </button>
      )}
      {mayEdit && !editing && (
        <button type="button" className="btn btn-primary btn-sm" onClick={onStartEditing}>
          <Pencil data-icon="inline-start" aria-hidden="true" />
          Edit
        </button>
      )}
      {mayEdit && (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              className="btn btn-ghost btn-sm btn-square"
              aria-label="Dashboard actions"
            >
              <EllipsisVertical className="h-4 w-4" aria-hidden="true" />
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem disabled={busy} onSelect={onToggleSharing}>
              {shared ? (
                <Lock className="h-4 w-4" aria-hidden="true" />
              ) : (
                <Users className="h-4 w-4" aria-hidden="true" />
              )}
              {shared ? "Make private" : "Share with project"}
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={onOpenSettings}>
              <Settings className="h-4 w-4" aria-hidden="true" />
              Dashboard settings
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              className="text-error data-[highlighted]:text-error"
              onSelect={onRequestDelete}
            >
              <Trash2 className="h-4 w-4" aria-hidden="true" />
              Delete dashboard
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </>
  );
}

interface DashboardHeaderProps extends DashboardViewActionsProps {
  dashboard: DashboardResponse | undefined;
  newMeta: NewDashboardMeta;
  nameMissing: boolean;
  onNameChange: (name: string) => void;
}

/** Title row: the stored dashboard's details and actions, or a new dashboard's name field. */
export function DashboardHeader({
  dashboard,
  newMeta,
  nameMissing,
  onNameChange,
  ...actions
}: DashboardHeaderProps) {
  const { openAgent } = actions;
  return (
    // Lay out by the content width, not the viewport: the Agent sidebar narrows it.
    <div className="@container mb-4">
      <div className="flex flex-col gap-3 @2xl:flex-row @2xl:items-start @2xl:justify-between @2xl:gap-4">
        <div className="flex min-w-0 items-start gap-2">
          <AppLink
            href="/dashboards"
            className="btn btn-ghost btn-sm btn-square shrink-0"
            aria-label="All dashboards"
          >
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          </AppLink>
          {dashboard ? (
            <div className="min-w-0">
              <h1 className="truncate text-xl font-medium">{dashboard.name}</h1>
              {dashboard.description && (
                <p className="mt-1 text-sm text-base-content/70">{dashboard.description}</p>
              )}
              <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-base-content/60">
                <VisibilityLabel visibility={dashboard.visibility} />
                <span>by {dashboard.owner_username}</span>
                <span title={formatDateTime(dashboard.updated_at)}>
                  Updated {formatRelativeTime(dashboard.updated_at)}
                </span>
                {dashboard.chip_id && (
                  <span>
                    Default chip <span className="font-mono">{dashboard.chip_id}</span>
                  </span>
                )}
              </p>
            </div>
          ) : (
            <div className="min-w-0 flex-1">
              <h1 className="sr-only">New dashboard</h1>
              <input
                className={`input input-sm w-full text-base font-medium sm:w-80 ${
                  nameMissing ? "input-error" : ""
                }`}
                aria-label="Dashboard name"
                aria-invalid={nameMissing || undefined}
                aria-describedby={nameMissing ? "new-dashboard-name-error" : undefined}
                placeholder="Untitled dashboard"
                maxLength={200}
                value={newMeta.name}
                onChange={(event) => onNameChange(event.target.value)}
              />
              {nameMissing && (
                <p id="new-dashboard-name-error" className="mt-1 text-xs text-error">
                  Name the dashboard before saving
                </p>
              )}
              {newMeta.description && (
                <p className="mt-1 text-sm text-base-content/70">{newMeta.description}</p>
              )}
              <p className="mt-1 text-xs text-base-content/60">
                Draft, not saved yet. It is created private when you save.
              </p>
            </div>
          )}
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2 @2xl:justify-end">
          {dashboard ? (
            <DashboardViewActions {...actions} />
          ) : (
            openAgent && (
              <button type="button" className="btn btn-sm" onClick={openAgent}>
                <Bot data-icon="inline-start" aria-hidden="true" />
                Ask Agent
              </button>
            )
          )}
        </div>
      </div>
    </div>
  );
}
