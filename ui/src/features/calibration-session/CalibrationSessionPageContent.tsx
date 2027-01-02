import { useEffect, useId, useRef, useState } from "react";

import { ChevronRight, Info } from "lucide-react";
import { AppLink } from "@/components/ui/AppLink";

import { useGetAgentConfig } from "@/client/agent/agent";
import {
  getGetCalibrationSessionQueryKey,
  useGetCalibrationSession,
} from "@/client/calibration-session/calibration-session";
import { sessionStatusLabel } from "@/features/agent-session/interventionLabels";
import { projectRequest, useLinkedProject } from "@/features/agent-session/useLinkedProject";
import {
  sessionAuditHref,
  sessionStatusBadgeClass,
} from "@/features/execution/agentSessionDisplay";
import { ExecutionBreadcrumbs } from "@/features/execution/ExecutionAreaNav";
import { ExecutionActor } from "@/features/execution/ExecutionAttribution";
import { CalibrationSessionStatusBadge } from "@/features/execution/CalibrationSessionStatus";
import { ReportedOriginBadge } from "@/features/execution/ExecutionCalibrationContext";
import { getStatusBadgeClass } from "@/features/execution/ExecutionListCard";
import { useCalibrationRun } from "@/features/execution/useCalibrationRun";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageContainer } from "@/components/ui/PageContainer";
import { CopyLinkButton } from "@/components/ui/CopyLinkButton";
import { PageHeader } from "@/components/ui/PageHeader";
import { QubitTile } from "@/components/ui/QubitTile";
import { useAuth } from "@/contexts/AuthContext";
import {
  dispatchStatusStyle,
  runDisplayName,
  runKindLabel,
  runTriggerLabel,
} from "@/lib/agentChat/chatCalibrationSession";
import {
  type ExecutionCrumb,
  calibrationSessionCrumbs,
  executionDetailHref,
  runAnchorId,
  runIdFromHash,
} from "@/lib/executionArea";
import { useSessionReturn } from "@/hooks/url-state/useSessionReturnUrlState";
import { filterResultText } from "@/lib/filterResult";
import { transformSummary } from "@/lib/transformStep";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import { formatDateTime } from "@/lib/utils/datetime";
import type {
  CalibrationAgentSessionChild,
  CalibrationRunResponse,
  ExecutionResponseSummary,
} from "@/schemas";

import { CalibrationRunOverview } from "./CalibrationRunOverview";
import { CalibrationSearchProgress } from "./CalibrationSearchProgress";
import { CalibrationSessionAuditTimeline } from "./CalibrationSessionAuditTimeline";
import { CloseCalibrationSessionButton } from "./CloseCalibrationSessionButton";
import { RunTriagePanel, triageActive } from "./RunTriagePanel";

/** How often an open session is read again while the page shows it. */
const REFRESH_MS = 15_000;

/** An objective longer than this, or on several lines, is also shown whole below the heading. */
const LONG_OBJECTIVE = 120;

/** The run the page's `#run-…` fragment names, read again when the fragment changes. */
function useTargetRunId(): string | null {
  const [runId, setRunId] = useState<string | null>(null);
  useEffect(() => {
    const read = () => setRunId(runIdFromHash(window.location.hash));
    read();
    window.addEventListener("hashchange", read);
    return () => window.removeEventListener("hashchange", read);
  }, []);
  return runId;
}

/** Builds the link to one execution of the session. */
type ExecutionLink = (chipId: string, executionId: string) => string;

/** The heading of a page that could not show its session. */
function PlainHeader({ crumbs }: { crumbs: ExecutionCrumb[] }) {
  return (
    <>
      <ExecutionBreadcrumbs crumbs={crumbs} />
      <PageHeader title="Calibration session" className="mt-2" />
    </>
  );
}

/** Words for the planned-step states that have no execution behind them. */
const STEP_STATUS_LABELS: Record<string, string> = {
  skipped: "not reached",
  not_recorded: "not recorded",
};

function StatusBadge({ status }: { status: string }) {
  return (
    <span className={`badge badge-soft badge-sm ${getStatusBadgeClass(status)}`}>
      {STEP_STATUS_LABELS[status] ?? status}
    </span>
  );
}

function ExecutionLinks({
  chipId,
  executions,
  executionLink,
}: {
  chipId: string;
  executions: ExecutionResponseSummary[];
  executionLink: ExecutionLink;
}) {
  if (executions.length === 0) return null;
  return (
    <ul className="flex flex-col gap-1">
      {executions.map((execution) => (
        <li key={execution.execution_id} className="flex items-center justify-between gap-2">
          <AppLink
            href={executionLink(chipId, execution.execution_id)}
            className="link link-hover truncate font-mono text-xs"
          >
            {execution.execution_id}
          </AppLink>
          <StatusBadge status={execution.status} />
        </li>
      ))}
    </ul>
  );
}

/** What a run's Agent triage panel needs from the page. */
interface TriageContext {
  projectId: string | null;
  username: string | null | undefined;
  agentEnabled: boolean;
  onChanged: () => void;
}

/** The run's recorded steps, or its executions when no step was recorded. */
function RecordedSteps({
  run,
  executionLink,
}: {
  run: CalibrationRunResponse;
  executionLink: ExecutionLink;
}) {
  const steps = run.run_progress?.steps ?? [];
  if (steps.length === 0) {
    return (
      <ExecutionLinks
        chipId={run.chip_id}
        executions={run.executions ?? []}
        executionLink={executionLink}
      />
    );
  }
  return (
    <ol className="flex flex-col gap-1">
      {steps.map((step) => (
        <li
          key={step.key || step.index}
          className="flex items-center justify-between gap-2 text-xs"
        >
          <span className="min-w-0 truncate">
            {step.index}. {step.name}
            {step.transform ? (
              // A schedule runs no task; its recorded decision is its result.
              <span className="text-base-content/60"> · {transformSummary(step.transform)}</span>
            ) : null}
            {step.filter_result ? (
              <span className="text-base-content/60">
                {" "}
                · {filterResultText(step.filter_result)}
              </span>
            ) : null}
          </span>
          <span className="flex shrink-0 items-center gap-2">
            {step.execution_id ? (
              <AppLink
                href={executionLink(run.chip_id, step.execution_id)}
                className="link link-hover font-mono"
              >
                {step.execution_id}
              </AppLink>
            ) : null}
            <StatusBadge status={step.status} />
          </span>
        </li>
      ))}
    </ol>
  );
}

/** Whether the run may have a stored spec to draw its workflow from: a task or a refused run has none. */
function mayHaveWorkflow(run: CalibrationRunResponse): boolean {
  return (
    run.run_kind !== "task" && run.run_kind !== "agent_action" && run.dispatch_status !== "rejected"
  );
}

/**
 * What the run did: its recorded steps, and once opened its whole planned workflow, which is read
 * for this run alone. A run without a stored workflow keeps its recorded steps.
 */
function RunWorkflow({
  run,
  projectId,
  executionLink,
  defaultOpen,
}: {
  run: CalibrationRunResponse;
  projectId: string | null;
  executionLink: ExecutionLink;
  defaultOpen: boolean;
}) {
  const panelId = useId();
  const [openChoice, setOpenChoice] = useState<boolean | null>(null);
  const available = mayHaveWorkflow(run);
  const isOpen = available && (openChoice ?? defaultOpen);
  const {
    run: detail,
    isLoading,
    isError,
  } = useCalibrationRun(
    isOpen ? { sessionId: run.calibration_session_id, runId: run.run_id } : null,
    projectId,
  );
  const overview = isOpen ? detail?.workflow_overview : null;
  const hasNone = isOpen && detail !== undefined && !overview;
  return (
    <>
      {available && !hasNone ? (
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="btn btn-ghost btn-xs -ml-2"
            aria-expanded={isOpen}
            aria-controls={panelId}
            onClick={() => setOpenChoice(!isOpen)}
          >
            <ChevronRight
              data-icon="inline-start"
              className={`transition-transform ${isOpen ? "rotate-90" : ""}`}
              aria-hidden="true"
            />
            Planned workflow
          </button>
          {isLoading ? (
            <span role="status" className="text-xs text-base-content/60">
              Loading workflow…
            </span>
          ) : null}
          {isError && !overview ? (
            <span role="alert" className="text-xs">
              The workflow could not be loaded
            </span>
          ) : null}
        </div>
      ) : null}
      <div id={panelId}>
        {overview ? (
          <CalibrationRunOverview
            overview={overview}
            executionHref={(executionId) => executionLink(run.chip_id, executionId)}
          />
        ) : (
          <RecordedSteps run={run} executionLink={executionLink} />
        )}
      </div>
    </>
  );
}

/** One run: its launch, then each planned step and the execution it ran in. */
function CalibrationRunItem({
  run,
  executionLink,
  targeted,
  defaultOpen,
  triage,
}: {
  run: CalibrationRunResponse;
  executionLink: ExecutionLink;
  /** Whether its workflow is open until the user chooses. */
  defaultOpen: boolean;
  /** Whether the link that opened the page pointed at this run. */
  targeted: boolean;
  triage: TriageContext;
}) {
  const dispatch = dispatchStatusStyle(run.dispatch_status);
  const trigger = runTriggerLabel(run.trigger);
  return (
    <li
      id={runAnchorId(run.run_id)}
      className={`flex scroll-mt-20 flex-col gap-2.5 px-4 py-3.5 ${
        targeted ? "bg-base-200/60" : ""
      }`}
      aria-current={targeted ? "location" : undefined}
      data-testid="calibration-run"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-sm font-medium">{runDisplayName(run)}</span>
        <span className="badge badge-outline badge-xs">{runKindLabel(run.run_kind)}</span>
        {trigger ? <span className="badge badge-ghost badge-xs">{trigger}</span> : null}
        <span className={`badge badge-soft badge-xs ${dispatch.badge}`}>{dispatch.label}</span>
        {run.run_progress ? <StatusBadge status={run.run_progress.status} /> : null}
        {run.reported_origin ? <ReportedOriginBadge origin={run.reported_origin} /> : null}
        <span className="ml-auto text-xs text-base-content/55 tabular-nums">
          {run.requested_by} · {formatDateTime(run.requested_at)}
        </span>
      </div>
      {run.dispatch_status === "unknown" ? (
        <p className="text-xs text-warning">
          Start not confirmed: it may be running or may still start, even after close. Check the
          Execution list before starting it again.
        </p>
      ) : null}
      {run.dispatch_status === "rejected" && run.error ? (
        <p className="text-xs text-base-content/60">Not started: {run.error}</p>
      ) : null}
      <RunWorkflow
        run={run}
        projectId={triage.projectId}
        executionLink={executionLink}
        defaultOpen={defaultOpen}
      />
      <RunTriagePanel run={run} {...triage} />
    </li>
  );
}

/** Says that a list shows only the most recent children, and how many there are in all. */
function ListedOf({ shown, total, noun }: { shown: number; total: number; noun: string }) {
  if (total <= shown) return null;
  return (
    <p className="text-xs text-base-content/60" data-testid="calibration-list-cut">
      Showing the latest {shown} of {total} {noun}. Close checks every one of them.
    </p>
  );
}

function AgentSessionItem({
  chipId,
  agent,
  projectId,
  executionLink,
}: {
  chipId: string;
  agent: CalibrationAgentSessionChild;
  projectId: string | null;
  executionLink: ExecutionLink;
}) {
  const executions = agent.executions ?? [];
  return (
    <li className="flex flex-col gap-2 px-4 py-3.5" data-testid="calibration-agent-session">
      <div className="flex flex-wrap items-center gap-2">
        <AppLink
          href={sessionAuditHref(agent.session_id, projectId)}
          className="link link-hover text-sm font-medium"
        >
          Agent session
        </AppLink>
        <span className={`badge badge-soft badge-sm ${sessionStatusBadgeClass(agent.status)}`}>
          {sessionStatusLabel(agent.status)}
        </span>
        {agent.calibration_admission === "pending" ? (
          <span className="badge badge-soft badge-sm badge-warning">Not admitted yet</span>
        ) : null}
        {agent.calibration_admission === "rejected" ? (
          <span className="badge badge-soft badge-sm">Rejected</span>
        ) : null}
        <span className="text-xs text-base-content/60">
          {agent.autonomy === "auto" ? "Autonomous calibration" : "Confirm each step"} ·{" "}
          {agent.action_count} action{agent.action_count === 1 ? "" : "s"}
        </span>
        <span className="ml-auto text-xs text-base-content/60">
          {agent.created_by} · {formatDateTime(agent.created_at)}
        </span>
      </div>
      <div className="flex flex-wrap gap-1">
        {agent.qids.map((qid) => (
          <QubitTile key={qid} qid={qid} />
        ))}
      </div>
      <ExecutionLinks chipId={chipId} executions={executions} executionLink={executionLink} />
    </li>
  );
}

export function CalibrationSessionPageContent({
  calibrationSessionId,
}: {
  calibrationSessionId: string;
}) {
  const linked = useLinkedProject();
  const { username } = useAuth();
  const projectId = linked.status === "ready" ? linked.projectId : null;
  const sessionReturn = useSessionReturn();
  const crumbs = calibrationSessionCrumbs(sessionReturn, projectId);
  const targetRunId = useTargetRunId();
  // Opened from the Executions list, an execution page returns to that list's view, as long as
  // the execution is on the chip that view shows.
  const executionLink: ExecutionLink = (chipId, executionId) =>
    executionDetailHref(
      chipId,
      executionId,
      projectId,
      sessionReturn.from === "executions" && sessionReturn.list.chip === chipId
        ? sessionReturn.list
        : undefined,
    );
  const { data: agentConfigResponse } = useGetAgentConfig();
  const agentEnabled = agentConfigResponse?.data?.enabled === true;
  const session = useGetCalibrationSession(calibrationSessionId, {
    query: {
      queryKey: [...getGetCalibrationSessionQueryKey(calibrationSessionId), projectId],
      enabled: projectId !== null,
      // A closed session is still read while a triage of one of its runs works.
      refetchInterval: (query) => {
        const detail = query.state.data?.data;
        const triaging = (detail?.runs ?? []).some((run) => triageActive(run.triage));
        return detail?.status === "open" || triaging ? REFRESH_MS : false;
      },
    },
    request: projectId ? projectRequest(projectId) : undefined,
  });
  const data = session.data?.data;
  const targetRunShown =
    targetRunId !== null && (data?.runs ?? []).some((run) => run.run_id === targetRunId);

  // The fragment's run appears only once the session has loaded, after the browser looked for
  // it; bring it into view then, once per fragment.
  const scrolledToRun = useRef<string | null>(null);
  useEffect(() => {
    if (!targetRunId || !targetRunShown || scrolledToRun.current === targetRunId) return;
    scrolledToRun.current = targetRunId;
    document.getElementById(runAnchorId(targetRunId))?.scrollIntoView({ block: "start" });
  }, [targetRunId, targetRunShown]);

  if (linked.status === "unavailable" || linked.status === "no_project") {
    return (
      <PageContainer maxWidth>
        <PlainHeader crumbs={crumbs} />
        <div role="alert" className="alert alert-error alert-soft">
          <span>
            {linked.status === "unavailable"
              ? `This calibration session belongs to project ${linked.projectId}, which your account cannot open. Ask a project owner for access.`
              : "Your account has no project, so this calibration session cannot be opened. Ask a project owner for access."}
          </span>
        </div>
      </PageContainer>
    );
  }
  if (linked.status === "pending" || session.isLoading) {
    return (
      <PageContainer maxWidth>
        <div className="flex flex-col gap-4" aria-busy="true">
          <div className="skeleton h-8 w-60" />
          <div className="skeleton h-32 w-full" />
        </div>
      </PageContainer>
    );
  }
  if (session.isError || !data) {
    return (
      <PageContainer maxWidth>
        <PlainHeader crumbs={crumbs} />
        <div role="alert" className="alert alert-error alert-soft">
          <span>
            {getApiErrorMessage(session.error, "This calibration session could not be loaded")}
          </span>
        </div>
      </PageContainer>
    );
  }

  const runs = data.runs ?? [];
  // The linked run's workflow opens with the page, else the latest run's.
  const openRunId = targetRunShown ? targetRunId : runs[runs.length - 1]?.run_id;
  const agents = data.agent_sessions ?? [];
  const runTotal = data.run_total ?? runs.length;
  const agentTotal = data.agent_session_total ?? agents.length;
  const decisionTotal = data.decision_total ?? 0;
  const blockers = data.close_blockers ?? [];
  const unknownAgentStarts = (data.unknown_starts ?? []).map((start) => start.child_id);
  const isOpen = data.status === "open";
  const isAutomatic = data.origin === "automatic";
  const longObjective = data.objective.length > LONG_OBJECTIVE || data.objective.includes("\n");
  const canClose = isOpen && projectId && username === data.created_by;
  return (
    <PageContainer maxWidth>
      <header className="mb-5 space-y-2.5 border-b border-base-300/60 pb-4">
        <ExecutionBreadcrumbs crumbs={crumbs} />
        <div className="space-y-1">
          <p className="text-[11px] font-medium tracking-wide text-base-content/45 uppercase">
            {isAutomatic ? "Automatic calibration session" : "Calibration session"}
          </p>
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <h1 className="line-clamp-3 min-w-0 text-2xl font-semibold tracking-tight wrap-anywhere">
                {data.objective}
              </h1>
              <CalibrationSessionStatusBadge status={data.status} />
              {isAutomatic ? (
                <span
                  className="badge badge-ghost badge-sm"
                  title="QDash created this session for a run started without one"
                >
                  Automatic
                </span>
              ) : null}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <CopyLinkButton className="btn btn-ghost btn-sm" />
              {canClose ? (
                <CloseCalibrationSessionButton
                  calibrationSessionId={calibrationSessionId}
                  projectId={projectId}
                  blockers={blockers}
                  unknownRuns={data.unknown_runs ?? []}
                  unknownAgentStarts={unknownAgentStarts}
                  onClosed={() => void session.refetch()}
                />
              ) : null}
            </div>
          </div>
        </div>
        {longObjective ? (
          <p className="text-sm whitespace-pre-wrap text-base-content/80 wrap-anywhere">
            {data.objective}
          </p>
        ) : null}
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-base-content/60">
          <span className="font-mono text-base-content/75">Chip {data.chip_id}</span>
          <span aria-hidden="true" className="text-base-content/25">
            ·
          </span>
          <ExecutionActor actor={{ username: data.created_by }} />
          <span aria-hidden="true" className="text-base-content/25">
            ·
          </span>
          <span className="tabular-nums">
            {formatDateTime(data.created_at)}
            {!isOpen && data.closed_at ? ` → ${formatDateTime(data.closed_at)}` : ""}
          </span>
          <span aria-hidden="true" className="text-base-content/25">
            ·
          </span>
          <span className="tabular-nums">
            {runTotal} {runTotal === 1 ? "run" : "runs"}
          </span>
          <span aria-hidden="true" className="text-base-content/25">
            ·
          </span>
          <span className="tabular-nums">
            {agentTotal} {agentTotal === 1 ? "agent session" : "agent sessions"}
          </span>
          {blockers.length > 0 ? (
            <>
              <span aria-hidden="true" className="text-base-content/25">
                ·
              </span>
              <span className="tabular-nums text-info">
                <span className="font-medium">{blockers.length}</span> active
              </span>
            </>
          ) : null}
          {decisionTotal > 0 ? (
            <>
              <span aria-hidden="true" className="text-base-content/25">
                ·
              </span>
              <span className="tabular-nums">
                <span className="font-medium text-base-content/80">{decisionTotal}</span>{" "}
                {decisionTotal === 1 ? "decision" : "decisions"}
              </span>
            </>
          ) : null}
        </div>
      </header>

      <div className="flex flex-col gap-4">
        <section
          className="overflow-hidden rounded-box border border-base-300/70 bg-base-100"
          aria-label="Runs"
        >
          <div className="flex items-center justify-between gap-2 border-b border-base-300/50 bg-base-200/35 px-4 py-2.5">
            <div className="flex items-center gap-2">
              <h2 className="text-xs font-semibold tracking-wide text-base-content/70 uppercase">
                Runs
              </h2>
              <span className="badge badge-ghost badge-xs tabular-nums">{runTotal}</span>
            </div>
            <ListedOf shown={runs.length} total={runTotal} noun="runs" />
          </div>
          {targetRunId && !targetRunShown ? (
            <div
              role="status"
              className="alert alert-info alert-soft m-4 text-sm"
              data-testid="calibration-run-not-listed"
            >
              <Info className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span className="wrap-anywhere">
                {runs.length > 0
                  ? `Run ${targetRunId} is not among the latest ${runs.length} runs listed here.`
                  : `Run ${targetRunId} is not listed here.`}{" "}
                Its executions stay on the Execution list.
              </span>
            </div>
          ) : null}
          {runs.length === 0 ? (
            <div className="p-4">
              <EmptyState
                title="No runs"
                description="Runs started with this session's ID appear here"
                emoji="empty"
              />
            </div>
          ) : (
            <ul className="flex flex-col divide-y divide-base-300/50">
              {runs.map((run) => (
                <CalibrationRunItem
                  key={run.run_id}
                  run={run}
                  executionLink={executionLink}
                  targeted={run.run_id === targetRunId}
                  defaultOpen={run.run_id === openRunId}
                  triage={{
                    projectId,
                    username,
                    agentEnabled,
                    onChanged: () => void session.refetch(),
                  }}
                />
              ))}
            </ul>
          )}
        </section>

        <CalibrationSearchProgress
          experiments={data.experiments ?? []}
          trackedParameters={data.tracked_parameters ?? []}
          recommendation={data.recommendation}
          latestRun={data.latest_requested_run}
          executionHref={(executionId) => executionLink(data.chip_id, executionId)}
        />

        <section
          className={
            agents.length === 0
              ? "rounded-box border border-dashed border-base-300/70 bg-base-200/15 px-4 py-2.5"
              : "overflow-hidden rounded-box border border-base-300/70 bg-base-100"
          }
          aria-label="Agent sessions"
        >
          {agents.length === 0 ? (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-xs font-semibold tracking-wide text-base-content/55 uppercase">
                Agent sessions
              </h2>
              <span className="text-xs text-base-content/45">No agent sessions</span>
            </div>
          ) : (
            <>
              <div className="flex items-center justify-between gap-2 border-b border-base-300/50 bg-base-200/35 px-4 py-2.5">
                <div className="flex items-center gap-2">
                  <h2 className="text-xs font-semibold tracking-wide text-base-content/70 uppercase">
                    Agent sessions
                  </h2>
                  <span className="badge badge-ghost badge-xs tabular-nums">{agentTotal}</span>
                </div>
                <ListedOf shown={agents.length} total={agentTotal} noun="agent sessions" />
              </div>
              <ul className="flex flex-col divide-y divide-base-300/50">
                {agents.map((agent) => (
                  <AgentSessionItem
                    key={agent.session_id}
                    chipId={data.chip_id}
                    agent={agent}
                    projectId={projectId}
                    executionLink={executionLink}
                  />
                ))}
              </ul>
            </>
          )}
        </section>

        {projectId ? (
          <details className="group overflow-hidden rounded-box border border-base-300/70 bg-base-100">
            <summary className="flex cursor-pointer list-none items-center gap-2 bg-base-200/25 px-4 py-2.5 text-xs hover:bg-base-200/50">
              <ChevronRight
                className="size-3.5 shrink-0 text-base-content/50 transition-transform group-open:rotate-90"
                aria-hidden="true"
              />
              <span className="font-semibold tracking-wide text-base-content/70 uppercase">
                Audit trail
              </span>
              <span className="text-base-content/45">Decisions, runs, and agent session steps</span>
            </summary>
            <div className="border-t border-base-300/50 p-3">
              <CalibrationSessionAuditTimeline
                calibrationSessionId={calibrationSessionId}
                projectId={projectId}
              />
            </div>
          </details>
        ) : null}

        <footer className="space-y-1 border-t border-base-300/50 pt-3 text-[11px] text-base-content/50">
          {!isOpen ? (
            <p className="tabular-nums">
              Closed{" "}
              {data.close_origin === "automatic"
                ? "Automatically, when its work ended"
                : data.closed_by}{" "}
              · {formatDateTime(data.closed_at ?? null)}
              {data.closing_note ? ` — ${data.closing_note}` : ""}
            </p>
          ) : null}
          <p>
            It grants nothing: runs and agent sessions keep their own approvals.
            {isAutomatic
              ? " QDash created it for a run started without a session and closes it when everything in it has ended."
              : ""}
          </p>
        </footer>
      </div>
    </PageContainer>
  );
}
