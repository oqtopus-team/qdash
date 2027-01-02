import { useState, useEffect, useMemo, useRef, useCallback, useTransition } from "react";

import { useHotkey } from "@tanstack/react-hotkeys";
import { useRouter } from "@tanstack/react-router";
import { AlertCircle, ChevronLeft, ChevronRight, ExternalLink, StopCircle, X } from "lucide-react";
import { AppLink } from "@/components/ui/AppLink";

import {
  executionDetailPollInterval,
  executionListPollInterval,
  groupedExecutionStatuses,
} from "@/lib/executionPolling";
import { scopedExecutionsListQueryOptions } from "@/lib/browse/queryOptions";
import { isExecutionCancellable } from "@/lib/executionStatus";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import {
  type ExecutionListContext,
  type SessionReturnContext,
  executionDetailHref,
} from "@/lib/executionArea";
import { hasOpenModal } from "@/lib/utils/keyboard";

import { AgentSessionGroupRow } from "./AgentSessionGroupRow";
import {
  CalibrationSessionGroupRow,
  calibrationRowExecutions,
  calibrationRowKey,
} from "./CalibrationSessionGroupRow";
import { pluralize } from "./agentSessionDisplay";
import { ExecutionActivityChart } from "./ExecutionActivityChart";
import { ExecutionAgentSessionNotice } from "./ExecutionAgentSessionNotice";
import { ExecutionViewSwitch } from "./ExecutionAreaNav";
import { ExecutionCalibrationNotice } from "./ExecutionCalibrationContext";
import { ExecutionListCard } from "./ExecutionListCard";
import {
  type ActivityWindow,
  DEFAULT_ACTIVITY_WINDOW,
  EXECUTION_LIST_PAGE_SIZE,
  executionListParams,
  executionGroupsRequest,
  sortChipsByInstalledAt,
} from "./executionListQueries";

import type { ExecutionResponseSummary } from "@/schemas";

import { useListChips } from "@/client/chip/chip";
import { useListExecutions, useListExecutionGroups } from "@/client/execution/execution";
import { InvestigateWithAiButton } from "@/features/chat/InvestigateWithAiButton";
import { CancelExecutionModal } from "@/features/execution/CancelExecutionModal";
import { ExecutionRunSummary } from "@/features/execution/ExecutionRunSummary";
import { NodeTaskLoadError } from "@/features/execution/NodeTaskControls";
import { graphRunActivity } from "@/features/execution/executionRunActivity";
import { ExecutionSidebarTaskList } from "@/features/execution/ExecutionSidebarTaskList";
import {
  EXECUTION_GRAPH_PARAMS,
  EXECUTION_METADATA_PARAMS,
} from "@/features/execution/executionDetailPrefetch";
import { TransformStepOutcome } from "@/features/execution/TransformStepOutcome";
import { useReloadOnceEnded } from "@/features/execution/useReloadOnceEnded";
import { isTransformExecution } from "@/lib/transformStep";
import { ChipSelector } from "@/components/selectors/ChipSelector";
import { DateSelector } from "@/components/selectors/DateSelector";
import { PageContainer } from "@/components/ui/PageContainer";
import { PageFiltersBar } from "@/components/ui/PageFiltersBar";
import { PageHeader } from "@/components/ui/PageHeader";
import { ExecutionPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { TaskMessagePanel } from "@/components/ui/TaskMessagePanel";
import { useToast } from "@/components/ui/Toast";
import { useProject } from "@/contexts/ProjectContext";
import {
  useBrowseExecution,
  useBrowseExecutionGraph,
  useBrowseProject,
} from "@/hooks/useBrowseQueries";
import { useExecutionCancellation } from "@/hooks/useExecutionCancellation";
import { useDateNavigation } from "@/hooks/useDateNavigation";
import { useExecutionUrlState } from "@/hooks/url-state";

function PaginationControls({
  currentPage,
  onPageChange,
  hasMore,
  totalPages,
}: {
  currentPage: number;
  onPageChange: (page: number) => void;
  hasMore: boolean;
  totalPages?: number;
}) {
  const isNextDisabled = totalPages !== undefined ? currentPage >= totalPages : !hasMore;
  const pageLabel =
    totalPages !== undefined ? `Page ${currentPage} of ${totalPages}` : `Page ${currentPage}`;

  return (
    <div className="flex justify-center items-center gap-2 sm:gap-4 my-3 sm:my-4 px-4">
      <button
        onClick={() => onPageChange(Math.max(1, currentPage - 1))}
        disabled={currentPage === 1}
        className="btn btn-xs sm:btn-sm btn-outline"
      >
        Prev
      </button>
      <span className="text-sm">{pageLabel}</span>
      <button
        onClick={() => onPageChange(currentPage + 1)}
        disabled={isNextDisabled}
        className="btn btn-xs sm:btn-sm btn-outline"
      >
        Next
      </button>
    </div>
  );
}

/** "2 calibration sessions and 1 agent session", naming only the kinds present. */
function groupedLabel(calibrationSessions: number, agentSessions: number): string {
  const parts = [
    calibrationSessions > 0 ? pluralize(calibrationSessions, "calibration session") : "",
    agentSessions > 0 ? pluralize(agentSessions, "agent session") : "",
  ].filter(Boolean);
  return parts.join(" and ") || "sessions";
}

/**
 * Execution history page listing workflow runs with task results and cancellation controls
 */
export function ExecutionPageContent() {
  // The chip, day, grouping and page live in the URL, so Back and links back restore them.
  // Calibration and agent sessions are grouped on the server; the flat list stays available.
  const {
    selectedChip,
    setSelectedChip,
    selectedDate,
    groupSessions,
    page: currentPage,
    changeChip,
    changeDate,
    changeGrouping,
    setPage,
    resetForProject,
  } = useExecutionUrlState();

  const { projectId } = useProject();
  const router = useRouter();
  const [expandedSessions, setExpandedSessions] = useState<ReadonlySet<string>>(new Set());
  const [selectedExecutionId, setSelectedExecutionId] = useState<string | null>(null);
  const [isSidebarOpen, setIsSidebarOpen] = useState(false);
  const [showCancelConfirm, setShowCancelConfirm] = useState(false);
  const [activityDays, setActivityDays] = useState<ActivityWindow>(DEFAULT_ACTIVITY_WINDOW);
  const sidebarRef = useRef<HTMLElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const executionCards = useRef(new Map<string, HTMLDivElement>());
  const pendingFocusRestore = useRef<string | null>(null);
  const executionListHeading = useRef<HTMLHeadingElement>(null);

  // Use custom hook for date navigation (unused but kept for potential future use)
  useDateNavigation(selectedChip || "", selectedDate, changeDate);

  // Get list of chips to set default
  const { data: chipsData } = useListChips();

  // Memoize sorted chips to avoid recalculating on every render
  const sortedChips = useMemo(
    () => sortChipsByInstalledAt(chipsData?.data?.chips ?? []),
    [chipsData?.data?.chips],
  );

  // Set when a project switch cleared the chip: the old chip's day and page go with it.
  const projectSwitched = useRef(false);

  // Set the latest chip as default when chips are loaded and no chip is selected from URL
  useEffect(() => {
    if (!selectedChip && sortedChips.length > 0) {
      const chipId = sortedChips[0].chip_id;
      // One URL update for the chip and the reset, so neither overwrites the other.
      if (projectSwitched.current) resetForProject(chipId);
      else setSelectedChip(chipId);
      projectSwitched.current = false;
    }
  }, [selectedChip, sortedChips, setSelectedChip, resetForProject]);

  const listParams = executionListParams(selectedChip || "", selectedDate, currentPage);
  const groupsRequest = executionGroupsRequest(listParams, projectId);

  // The list is read only for a chip of the open project. Around a project switch, or on Back
  // to another project's entry, the chip and the project briefly disagree; asking then would
  // show one project's chip under another, so the list waits for the project's chips.
  const chipsLoaded = !!chipsData?.data?.chips;
  const chipInProject = !!selectedChip && sortedChips.some((chip) => chip.chip_id === selectedChip);

  // The route loader prefetches whichever list the URL selects under these same keys.
  const { projectId: browseProjectId } = useBrowseProject();
  const flatList = useListExecutions(listParams, {
    query: {
      ...(browseProjectId && scopedExecutionsListQueryOptions(browseProjectId, listParams)),
      refetchInterval: (query) =>
        executionListPollInterval(
          (query.state.data?.data.executions ?? []).map((execution) => execution.status),
        ),
      enabled: chipInProject && !groupSessions && browseProjectId !== null,
    },
  });
  // Rows with each agent session grouped.
  const groupedList = useListExecutionGroups(listParams, {
    query: {
      queryKey: groupsRequest.queryKey,
      refetchInterval: (query) =>
        executionListPollInterval(groupedExecutionStatuses(query.state.data?.data.items ?? [])),
      enabled: chipInProject && groupSessions && projectId !== null,
    },
    request: groupsRequest.request,
  });
  const activeList = groupSessions ? groupedList : flatList;
  const { isError } = activeList;
  const isLoading = activeList.isLoading || (!!selectedChip && !chipsLoaded);
  // Rows of another project's chip are never shown, even when an earlier answer is cached.
  const executionData = chipInProject && browseProjectId ? flatList.data : undefined;
  const groupData = chipInProject ? groupedList.data?.data : undefined;
  const listTotal = groupSessions ? groupData?.total : executionData?.data?.total;

  // A page past the end, as from an old link or a list that shrank, moves to the last page
  // without a history entry.
  // The total is read only from the answer for this page's own request.
  useEffect(() => {
    if (listTotal == null) return;
    const lastPage = Math.max(1, Math.ceil(listTotal / EXECUTION_LIST_PAGE_SIZE));
    if (currentPage > lastPage) void setPage(lastPage, { replace: true });
  }, [currentPage, listTotal, setPage]);

  const cancelMutation = useExecutionCancellation(selectedExecutionId);
  const toast = useToast();

  // The panel reads the execution without its tasks, which can be thousands of documents: the
  // graph counts them per planned call, and an opened call reads its own.
  const {
    data: executionDetailData,
    isLoading: isDetailLoading,
    isError: isDetailError,
  } = useBrowseExecution(selectedExecutionId || "", EXECUTION_METADATA_PARAMS, {
    refetchInterval: (query) => executionDetailPollInterval(query.state.data?.data.status),
    // Only enable polling when an execution is selected
    enabled: !!selectedExecutionId,
  });
  const detailStatus = executionDetailData?.data.status;
  const detailPollInterval = executionDetailData
    ? executionDetailPollInterval(detailStatus)
    : false;
  // A transform step only selects or plans, so it has no tasks to show. Only the metadata tells,
  // so the graph waits for it.
  const isTransform = isTransformExecution(executionDetailData?.data.note);
  const {
    data: graphData,
    isLoading: isGraphLoading,
    isError: isGraphError,
    refetch: refetchGraph,
  } = useBrowseExecutionGraph(selectedExecutionId || "", EXECUTION_GRAPH_PARAMS, {
    refetchInterval: detailPollInterval,
    enabled: !!selectedExecutionId && !!executionDetailData && !isTransform,
  });
  const graph = graphData?.data;
  const runActivity = useMemo(() => graphRunActivity(graph?.nodes ?? []), [graph?.nodes]);
  useReloadOnceEnded(selectedExecutionId || "", projectId, detailStatus);

  // The executions on screen, in list order: the panel browses these.
  const cardData = useMemo<ExecutionResponseSummary[]>(() => {
    if (!groupSessions) return executionData?.data?.executions ?? [];
    return (groupData?.items ?? []).flatMap((item) => {
      if (item.kind === "execution") return item.execution ? [item.execution] : [];
      if (item.kind === "calibration_session") {
        const id = item.calibration_session?.calibration_session_id;
        return id && expandedSessions.has(calibrationRowKey(id))
          ? calibrationRowExecutions(item, expandedSessions)
          : [];
      }
      const sessionId = item.agent_session?.session_id;
      return sessionId && expandedSessions.has(sessionId)
        ? (item.children ?? []).map((child) => child.execution)
        : [];
    });
  }, [executionData, expandedSessions, groupData, groupSessions]);

  const selectedExecutionIndex = cardData.findIndex(
    (execution) => execution.execution_id === selectedExecutionId,
  );

  const handleCloseSidebar = useCallback(() => {
    if (selectedExecutionId) pendingFocusRestore.current = selectedExecutionId;
    if (sidebarRef.current) sidebarRef.current.scrollTop = 0;
    setIsSidebarOpen(false);
    setSelectedExecutionId(null);
  }, [selectedExecutionId]);

  // A list change applies its URL after the handler returns, so focus waits for the new list
  // rather than landing on a card of the old one.
  const [isChangingList, startListChange] = useTransition();

  useEffect(() => {
    if (isSidebarOpen || isLoading || isChangingList || !pendingFocusRestore.current) return;
    const firstId = cardData[0]?.execution_id;
    const target =
      executionCards.current.get(pendingFocusRestore.current) ??
      (firstId ? executionCards.current.get(firstId) : null) ??
      executionListHeading.current;
    target?.focus({ preventScroll: true });
    pendingFocusRestore.current = null;
  }, [cardData, isLoading, isSidebarOpen, isChangingList]);

  useEffect(() => {
    if (isSidebarOpen) closeButtonRef.current?.focus({ preventScroll: true });
  }, [isSidebarOpen]);

  useEffect(() => {
    if (sidebarRef.current) sidebarRef.current.scrollTop = 0;
  }, [selectedExecutionId]);

  // Escape closes the detail sidebar unless a dialog is open; the cancel confirmation and any
  // other dialog close first.
  useHotkey("Escape", handleCloseSidebar, {
    enabled: () => isSidebarOpen && !showCancelConfirm && !hasOpenModal(),
    ignoreDefaultPrevented: true,
    conflictBehavior: "allow",
  });

  // A project switch shows another project's records: drop what this one had open.
  const shownProject = useRef(projectId);
  useEffect(() => {
    if (shownProject.current === projectId) return;
    const previous = shownProject.current;
    shownProject.current = projectId;
    pendingFocusRestore.current = null;
    setIsSidebarOpen(false);
    setSelectedExecutionId(null);
    setExpandedSessions(new Set());
    // Switching project clears the chip from the URL; the old chip's day and page go with it
    // when the new project's default chip is picked. The first project to load, and Back to an
    // entry of another project (which names its own chip), keep the view the URL holds.
    projectSwitched.current =
      previous !== null && !new URLSearchParams(router.latestLocation.searchStr).get("chip");
  }, [projectId, router]);

  const toggleSession = (sessionId: string) => {
    setExpandedSessions((current) => {
      const next = new Set(current);
      if (next.has(sessionId)) next.delete(sessionId);
      else next.add(sessionId);
      return next;
    });
  };

  const handleGroupingChange = (grouped: boolean) => {
    handleCloseSidebar();
    setExpandedSessions(new Set());
    startListChange(() => changeGrouping(grouped));
  };

  // Chip selection change handler. A day picked for one chip means nothing for another, so
  // the day and page reset with it.
  const handleChipChange = (chipId: string) => {
    handleCloseSidebar();
    setExpandedSessions(new Set());
    startListChange(() => changeChip(chipId || null));
  };

  // A new day starts on its first page.
  const handleDateChange = (date: string) => {
    handleCloseSidebar();
    setExpandedSessions(new Set());
    startListChange(() => changeDate(date));
  };

  const handlePageChange = (page: number) => {
    handleCloseSidebar();
    startListChange(() => setPage(page));
  };

  if (isLoading) return <ExecutionPageSkeleton />;
  if (isError) {
    return (
      <PageContainer>
        <PageHeader title="Execution" description="Workflow runs and their task results" />
        <ExecutionViewSwitch
          current="executions"
          chipId={selectedChip}
          projectId={projectId}
          className="mb-4"
        />
        <div role="alert" className="alert alert-error">
          <AlertCircle className="h-5 w-5" />
          <span>Execution history could not be loaded. Please try again.</span>
        </div>
      </PageContainer>
    );
  }

  // Generate unique key for execution
  const getExecutionKey = (execution: ExecutionResponseSummary) => `${execution.execution_id}`;

  const registerCard = (executionId: string, element: HTMLDivElement | null) => {
    if (element) executionCards.current.set(executionId, element);
    else executionCards.current.delete(executionId);
  };

  const handleCardClick = (execution: ExecutionResponseSummary) => {
    setSelectedExecutionId(execution.execution_id);
    setIsSidebarOpen(true);
  };

  const handleCancel = () => {
    const flowRunId = executionDetailData?.data?.note?.flow_run_id as string | undefined;
    if (!flowRunId) return;
    cancelMutation.mutate(
      { flowRunId },
      {
        onSuccess: () => {
          toast.success("Cancellation requested successfully");
          setShowCancelConfirm(false);
        },
        onError: (error) => {
          toast.error(getApiErrorMessage(error, "Failed to cancel execution"));
          setShowCancelConfirm(false);
        },
      },
    );
  };

  // A session or execution page opened from this list links back to this same view.
  const listContext: ExecutionListContext = {
    chip: selectedChip,
    date: selectedDate === "latest" ? null : selectedDate,
    flat: !groupSessions,
    page: currentPage,
  };
  const sessionReturn: SessionReturnContext = { from: "executions", list: listContext };

  const pageRows = groupSessions
    ? (groupData?.items.length ?? 0)
    : (executionData?.data?.executions.length ?? 0);
  const hasMorePages = pageRows >= EXECUTION_LIST_PAGE_SIZE;

  const total = listTotal;
  const totalPages =
    total != null ? Math.max(1, Math.ceil(total / EXECUTION_LIST_PAGE_SIZE)) : undefined;
  const shouldShowPagination = currentPage > 1 || hasMorePages || (totalPages ?? 1) > 1;

  return (
    <PageContainer>
      <PageHeader title="Execution" description="Workflow runs and their task results" />
      <ExecutionViewSwitch
        current="executions"
        chipId={selectedChip}
        projectId={projectId}
        className="mb-4"
      />
      <PageFiltersBar className="mb-4 sm:mb-6">
        <PageFiltersBar.Group>
          <PageFiltersBar.Item className="sm:w-64">
            <ChipSelector selectedChip={selectedChip || ""} onChipSelect={handleChipChange} />
          </PageFiltersBar.Item>
          <PageFiltersBar.Item className="sm:w-44">
            <DateSelector
              chipId={selectedChip || ""}
              selectedDate={selectedDate}
              onDateSelect={handleDateChange}
              disabled={!selectedChip}
            />
          </PageFiltersBar.Item>
        </PageFiltersBar.Group>
        <PageFiltersBar.Group>
          <PageFiltersBar.Item>
            <label className="choice-field gap-2 text-sm">
              <input
                type="checkbox"
                className="toggle toggle-sm"
                checked={groupSessions}
                onChange={(event) => handleGroupingChange(event.target.checked)}
              />
              <span>Group sessions</span>
            </label>
          </PageFiltersBar.Item>
        </PageFiltersBar.Group>
      </PageFiltersBar>
      <ExecutionActivityChart
        chipId={selectedChip || ""}
        days={activityDays}
        onDaysChange={setActivityDays}
        selectedDate={selectedDate}
        onDateSelect={handleDateChange}
      />
      <section aria-labelledby="recent-executions-heading">
        <div className="mb-3">
          <h2
            ref={executionListHeading}
            tabIndex={-1}
            id="recent-executions-heading"
            className="text-sm font-medium"
          >
            Recent executions
          </h2>
          <p className="text-sm text-base-content/60">
            {groupSessions && groupData
              ? groupData.grouped_executions > 0 ||
                groupData.agent_sessions > 0 ||
                (groupData.calibration_sessions ?? 0) > 0
                ? `${pluralize(groupData.total_executions, "execution")}, ${groupData.grouped_executions} of them in ${groupedLabel(groupData.calibration_sessions ?? 0, groupData.agent_sessions)}; ${pluralize(groupData.total, "row")}`
                : pluralize(groupData.total_executions, "execution")
              : total != null
                ? `${total} execution${total === 1 ? "" : "s"}`
                : `${cardData.length} shown`}
          </p>
        </div>
        {pageRows === 0 && (
          <div className="rounded-box border border-dashed border-base-300 bg-base-100 px-6 py-12 text-center">
            <h3 className="font-medium">No executions found</h3>
            <p className="mt-1 text-sm text-base-content/60">
              Try another chip or date to view execution history.
            </p>
          </div>
        )}
        <div className="grid grid-cols-1 gap-2">
          {groupSessions
            ? (groupData?.items ?? []).map((item) =>
                item.kind === "calibration_session" && item.calibration_session ? (
                  <CalibrationSessionGroupRow
                    key={`calibration:${item.calibration_session.calibration_session_id}`}
                    item={item}
                    projectId={projectId}
                    expanded={expandedSessions}
                    onToggle={toggleSession}
                    selectedExecutionId={selectedExecutionId}
                    isPanelOpen={isSidebarOpen}
                    onOpenExecution={handleCardClick}
                    registerCard={registerCard}
                    hasDayFilter={selectedDate !== "latest"}
                    sessionReturn={sessionReturn}
                  />
                ) : item.kind === "agent_session" && item.agent_session ? (
                  <AgentSessionGroupRow
                    key={`session:${item.agent_session.session_id}`}
                    item={item}
                    projectId={projectId}
                    isExpanded={expandedSessions.has(item.agent_session.session_id)}
                    onToggle={toggleSession}
                    selectedExecutionId={selectedExecutionId}
                    isPanelOpen={isSidebarOpen}
                    onOpenExecution={handleCardClick}
                    registerCard={registerCard}
                    hasDayFilter={selectedDate !== "latest"}
                    sessionReturn={sessionReturn}
                  />
                ) : item.execution ? (
                  <ExecutionListCard
                    key={getExecutionKey(item.execution)}
                    execution={item.execution}
                    isSelected={selectedExecutionId === item.execution.execution_id}
                    isPanelOpen={isSidebarOpen}
                    onOpen={handleCardClick}
                    registerCard={registerCard}
                  />
                ) : null,
              )
            : cardData.map((execution) => (
                <ExecutionListCard
                  key={getExecutionKey(execution)}
                  execution={execution}
                  isSelected={selectedExecutionId === execution.execution_id}
                  isPanelOpen={isSidebarOpen}
                  onOpen={handleCardClick}
                  registerCard={registerCard}
                />
              ))}
        </div>
        {shouldShowPagination && (
          <PaginationControls
            currentPage={currentPage}
            onPageChange={handlePageChange}
            hasMore={hasMorePages}
            totalPages={totalPages}
          />
        )}
      </section>
      <aside
        id="execution-details-panel"
        ref={sidebarRef}
        inert={!isSidebarOpen}
        aria-label="Execution details"
        aria-hidden={!isSidebarOpen}
        className={`fixed right-0 top-0 z-50 h-full w-full overflow-y-auto border-l border-base-300 bg-base-100 p-4 shadow-xl transition-transform duration-300 sm:w-3/4 sm:p-6 lg:w-2/5 ${isSidebarOpen ? "translate-x-0" : "translate-x-full"}`}
      >
        <button
          ref={closeButtonRef}
          onClick={handleCloseSidebar}
          className="btn btn-ghost btn-sm btn-circle absolute top-3 right-3 z-10 sm:top-4 sm:right-4"
          aria-label="Close execution details"
        >
          <X className="h-4 w-4" />
        </button>
        {selectedExecutionId && (
          <div>
            <nav aria-label="Browse executions" className="mb-4 flex items-center gap-2 pr-10">
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                aria-label="Previous execution"
                disabled={selectedExecutionIndex <= 0}
                onClick={() => handleCardClick(cardData[selectedExecutionIndex - 1])}
              >
                <ChevronLeft data-icon="inline-start" aria-hidden="true" />
                Previous
              </button>
              <span className="text-xs text-base-content/60" role="status">
                {selectedExecutionIndex >= 0
                  ? `${selectedExecutionIndex + 1} of ${cardData.length} on this page`
                  : "Outside current results"}
              </span>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                aria-label="Next execution"
                disabled={
                  selectedExecutionIndex < 0 || selectedExecutionIndex >= cardData.length - 1
                }
                onClick={() => handleCardClick(cardData[selectedExecutionIndex + 1])}
              >
                Next
                <ChevronRight data-icon="inline-end" aria-hidden="true" />
              </button>
            </nav>
            <div className="p-2 sm:p-4 bg-base-100 mb-4 sm:mb-6">
              <h2 className="text-sm font-medium pr-8">
                {cardData.find((exec) => getExecutionKey(exec) === selectedExecutionId)?.name ??
                  executionDetailData?.data?.name}
              </h2>
              <ExecutionAgentSessionNotice
                link={executionDetailData?.data?.agent_session}
                chipId={executionDetailData?.data?.chip_id || selectedChip || ""}
                className="mt-3"
              />
              <ExecutionCalibrationNotice
                link={executionDetailData?.data?.calibration_session}
                origin={executionDetailData?.data?.reported_origin}
                projectId={projectId}
                sessionReturn={sessionReturn}
                className="mt-3"
              />
              {executionDetailData?.data && (
                <ExecutionRunSummary
                  status={executionDetailData.data.status}
                  activity={runActivity}
                  startAt={executionDetailData.data.start_at}
                  elapsedTime={executionDetailData.data.elapsed_time}
                  className="mt-3"
                />
              )}
              <div className="mt-3 sm:mt-4 flex flex-wrap gap-2">
                <AppLink
                  href={executionDetailHref(
                    selectedChip || "",
                    selectedExecutionId,
                    projectId,
                    listContext,
                  )}
                  className="btn btn-primary btn-sm sm:btn-md"
                >
                  <ExternalLink data-icon="inline-start" />
                  View Details
                </AppLink>
                {(() => {
                  const selectedExec = cardData.find(
                    (exec) => getExecutionKey(exec) === selectedExecutionId,
                  );
                  const detailFlowRunId = executionDetailData?.data?.note?.flow_run_id as
                    | string
                    | undefined;
                  const isCancellable =
                    !!detailFlowRunId &&
                    isExecutionCancellable(
                      selectedExec?.status ?? executionDetailData?.data?.status,
                    );
                  return (
                    isCancellable && (
                      <button
                        onClick={() => setShowCancelConfirm(true)}
                        disabled={cancelMutation.isPending}
                        className="btn btn-error btn-sm sm:btn-md"
                      >
                        <StopCircle data-icon="inline-start" />
                        {cancelMutation.isPending ? "Cancelling..." : "Cancel"}
                      </button>
                    )
                  );
                })()}
              </div>
            </div>
            <div>
              <h3 className="mb-3 text-xs font-medium text-base-content/60 sm:mb-4">
                Execution Details
              </h3>
              {isDetailLoading && (
                <div role="status" className="flex items-center gap-2 py-4 text-base-content/60">
                  <span className="loading loading-spinner loading-sm" aria-hidden="true" />
                  Loading details...
                </div>
              )}
              {isDetailError && <div>Error loading details.</div>}
              {executionDetailData?.data.status === "failed" && selectedExecutionId && (
                // This panel is already a right-hand drawer, so the investigation
                // opens in the floating window instead of a second docked sidebar.
                <TaskMessagePanel
                  status="failed"
                  message={executionDetailData.data.message}
                  showEmptyFallback
                  className="mb-4"
                  action={
                    <InvestigateWithAiButton
                      target={{
                        executionId: selectedExecutionId,
                        chipId: executionDetailData.data.chip_id || null,
                      }}
                      surface="mini"
                    />
                  }
                />
              )}
              {executionDetailData && isTransform && (
                <TransformStepOutcome
                  note={executionDetailData.data.note}
                  status={executionDetailData.data.status}
                />
              )}
              {/* A failed reload keeps the graph read before, which polling may no longer correct. */}
              {!isTransform && isGraphError && !isDetailError && (
                <NodeTaskLoadError
                  message={
                    graph
                      ? "Could not refresh the tasks. They may be out of date."
                      : "Could not load the tasks."
                  }
                  onRetry={() => void refetchGraph()}
                  className="mb-2 rounded-field"
                />
              )}
              {!isTransform && graph && (
                <ExecutionSidebarTaskList
                  key={selectedExecutionId}
                  graph={graph}
                  pollInterval={detailPollInterval}
                />
              )}
              {!isTransform && isGraphLoading && !isDetailLoading && (
                <p role="status" className="flex items-center gap-2 text-sm text-base-content/60">
                  <span className="loading loading-spinner loading-sm" aria-hidden="true" />
                  Loading tasks
                </p>
              )}
            </div>
          </div>
        )}
      </aside>
      <CancelExecutionModal
        isOpen={showCancelConfirm}
        isPending={cancelMutation.isPending}
        onConfirm={handleCancel}
        onClose={() => setShowCancelConfirm(false)}
      />
    </PageContainer>
  );
}
