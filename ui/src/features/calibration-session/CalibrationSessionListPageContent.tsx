import { AppLink } from "@/components/ui/AppLink";

import { ChevronRight, X } from "lucide-react";

import type {
  CalibrationSessionOrigin,
  CalibrationSessionStatus,
  ListCalibrationSessionsParams,
} from "@/schemas";

import {
  getListCalibrationSessionsQueryKey,
  useListCalibrationSessions,
} from "@/client/calibration-session/calibration-session";
import { projectRequest, useLinkedProject } from "@/features/agent-session/useLinkedProject";
import { ExecutionViewSwitch } from "@/features/execution/ExecutionAreaNav";
import { ExecutionActor } from "@/features/execution/ExecutionAttribution";
import { CalibrationSessionStatusBadge } from "@/features/execution/CalibrationSessionStatus";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageContainer } from "@/components/ui/PageContainer";
import { PageFiltersBar } from "@/components/ui/PageFiltersBar";
import { PageHeader } from "@/components/ui/PageHeader";
import { ViewSwitch } from "@/components/ui/ViewSwitch";
import { useCalibrationSessionListUrlState } from "@/hooks/url-state/useCalibrationSessionListUrlState";
import {
  SESSION_ORIGIN_FILTERS as ORIGIN_FILTERS,
  SESSION_STATUS_FILTERS as STATUS_FILTERS,
  type SessionReturnContext,
  calibrationSessionDetailHref,
} from "@/lib/executionArea";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import { formatDateTime } from "@/lib/utils/datetime";

const PAGE_SIZE = 20;
const STATUS_LABELS: Record<(typeof STATUS_FILTERS)[number], string> = {
  all: "All",
  open: "Open",
  closed: "Closed",
};
const ORIGIN_LABELS: Record<(typeof ORIGIN_FILTERS)[number], string> = {
  all: "All origins",
  manual: "Created for an objective",
  automatic: "Automatic",
};

const DESCRIPTION = "Runs and agent sessions grouped by objective";

/**
 * The project's calibration sessions, newest first: one row per objective, linked to its page.
 * It is the Execution area's view by objective, next to the list of every execution.
 *
 * A run started without a session gets an automatic one, so the origin filter separates the
 * sessions people or agents created for an objective from those QDash created for single runs.
 * This page starts nothing.
 */
export function CalibrationSessionListPageContent() {
  const linked = useLinkedProject();
  const projectId = linked.status === "ready" ? linked.projectId : null;
  const {
    status: statusFilter,
    origin: originFilter,
    mine,
    chip,
    page: currentPage,
    setStatus,
    setOrigin,
    setMine,
    setChip,
    setPage,
  } = useCalibrationSessionListUrlState();
  // A session page opened from this list links back to it with the same filters and page.
  const sessionReturn: SessionReturnContext = {
    from: "sessions",
    list: { status: statusFilter, origin: originFilter, mine, chip, page: currentPage },
  };

  const params: ListCalibrationSessionsParams = {
    limit: PAGE_SIZE,
    skip: (currentPage - 1) * PAGE_SIZE,
    ...(statusFilter !== "all" ? { status: [statusFilter as CalibrationSessionStatus] } : {}),
    ...(originFilter !== "all" ? { origin: [originFilter as CalibrationSessionOrigin] } : {}),
    ...(mine ? { mine: true } : {}),
    ...(chip ? { chip_id: chip } : {}),
  };
  const list = useListCalibrationSessions(params, {
    query: {
      queryKey: [...getListCalibrationSessionsQueryKey(params), projectId],
      enabled: projectId !== null,
    },
    request: {
      ...(projectId ? projectRequest(projectId) : {}),
      paramsSerializer: { indexes: null },
    },
  });
  const items = list.data?.data.items ?? [];
  const hasMore = list.data?.data.has_more ?? false;

  if (linked.status === "unavailable" || linked.status === "no_project") {
    return (
      <PageContainer>
        <PageHeader title="Execution" description={DESCRIPTION} />
        <ExecutionViewSwitch current="sessions" chipId={chip} className="mb-4" />
        <div role="alert" className="alert alert-error alert-soft">
          <span>
            {linked.status === "unavailable"
              ? `These calibration sessions belong to project ${linked.projectId}, which your account cannot open. Ask a project owner for access.`
              : "Your account has no project, so no calibration session can be listed."}
          </span>
        </div>
      </PageContainer>
    );
  }

  return (
    <PageContainer>
      <PageHeader title="Execution" description={DESCRIPTION} />
      <ExecutionViewSwitch
        current="sessions"
        chipId={chip}
        projectId={projectId}
        className="mb-4"
      />
      <PageFiltersBar className="mb-4 sm:mb-6">
        <PageFiltersBar.Group className="sm:items-center">
          <PageFiltersBar.Item>
            <ViewSwitch
              items={STATUS_FILTERS.map((value) => ({ value, label: STATUS_LABELS[value] }))}
              value={statusFilter}
              onValueChange={setStatus}
              ariaLabel="Status"
              size="sm"
            />
          </PageFiltersBar.Item>
          <PageFiltersBar.Item className="sm:w-56">
            <select
              className="select select-sm w-full"
              aria-label="Origin"
              value={originFilter}
              onChange={(event) => {
                setOrigin(event.target.value as (typeof ORIGIN_FILTERS)[number]);
              }}
            >
              {ORIGIN_FILTERS.map((value) => (
                <option key={value} value={value}>
                  {ORIGIN_LABELS[value]}
                </option>
              ))}
            </select>
          </PageFiltersBar.Item>
          {chip ? (
            <PageFiltersBar.Item>
              <span className="badge badge-outline gap-1">
                Chip {chip}
                <button
                  type="button"
                  className="btn btn-ghost btn-xs btn-circle"
                  aria-label="Show every chip"
                  onClick={() => setChip(null)}
                >
                  <X className="h-3 w-3" aria-hidden="true" />
                </button>
              </span>
            </PageFiltersBar.Item>
          ) : null}
        </PageFiltersBar.Group>
        <PageFiltersBar.Group>
          <PageFiltersBar.Item>
            <label className="choice-field gap-2 text-sm">
              <input
                type="checkbox"
                className="toggle toggle-sm"
                checked={mine}
                onChange={(event) => setMine(event.target.checked)}
              />
              <span>Only mine</span>
            </label>
          </PageFiltersBar.Item>
        </PageFiltersBar.Group>
      </PageFiltersBar>

      <section aria-labelledby="calibration-sessions-heading">
        <h2 id="calibration-sessions-heading" className="sr-only">
          Calibration sessions
        </h2>
        {linked.status === "pending" || list.isLoading ? (
          <div className="grid grid-cols-1 gap-2" aria-busy="true">
            <div className="skeleton h-20 w-full" />
            <div className="skeleton h-20 w-full" />
            <div className="skeleton h-20 w-full" />
          </div>
        ) : list.isError ? (
          <div role="alert" className="alert alert-error alert-soft">
            <span>
              {getApiErrorMessage(list.error, "Calibration sessions could not be loaded")}
            </span>
          </div>
        ) : items.length === 0 ? (
          <EmptyState
            title="No calibration sessions"
            description={
              currentPage > 1
                ? "No more sessions match these filters"
                : "Sessions appear here when a run starts or someone creates one for an objective"
            }
            emoji="empty"
          />
        ) : (
          <ul className="divide-y divide-base-300/60 overflow-hidden rounded-box border border-base-300/70 bg-base-100">
            {items.map((session) => (
              <li
                key={session.calibration_session_id}
                className="flex items-center justify-between gap-4 px-4 py-3 transition-colors hover:bg-base-200/40"
              >
                <div className="min-w-0 flex-1">
                  <AppLink
                    href={calibrationSessionDetailHref(
                      session.calibration_session_id,
                      projectId,
                      sessionReturn,
                    )}
                    className="link link-hover line-clamp-2 text-sm font-medium wrap-anywhere"
                  >
                    {session.objective}
                  </AppLink>
                  <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-base-content/55">
                    <span className="tabular-nums">{formatDateTime(session.created_at)}</span>
                    <span aria-hidden="true" className="text-base-content/25">
                      ·
                    </span>
                    <ExecutionActor actor={{ username: session.created_by }} />
                    <span aria-hidden="true" className="text-base-content/25">
                      ·
                    </span>
                    <span className="font-mono">Chip {session.chip_id}</span>
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  {session.origin === "automatic" ? (
                    <span
                      className="badge badge-ghost badge-sm"
                      title="QDash created this session for a run started without one"
                    >
                      Automatic
                    </span>
                  ) : null}
                  <CalibrationSessionStatusBadge status={session.status} />
                  <ChevronRight className="size-4 text-base-content/30" aria-hidden="true" />
                </div>
              </li>
            ))}
          </ul>
        )}

        {currentPage > 1 || hasMore ? (
          <nav
            aria-label="Pages"
            className="my-3 flex items-center justify-center gap-2 sm:my-4 sm:gap-4"
          >
            <button
              type="button"
              className="btn btn-outline btn-xs sm:btn-sm"
              disabled={currentPage <= 1}
              onClick={() => setPage(currentPage - 1)}
            >
              Previous
            </button>
            <span className="text-sm">Page {currentPage}</span>
            <button
              type="button"
              className="btn btn-outline btn-xs sm:btn-sm"
              disabled={!hasMore}
              onClick={() => setPage(currentPage + 1)}
            >
              Next
            </button>
          </nav>
        ) : null}
      </section>
    </PageContainer>
  );
}
