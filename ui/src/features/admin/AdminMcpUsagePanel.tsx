import { useMemo, useState } from "react";

import { hashKey } from "@tanstack/react-query";
import { MessageSquare, X } from "lucide-react";

import {
  GetAdminMcpUsageSummarySortBy,
  type GetAdminMcpUsageSummarySource,
  type ProjectListItem,
} from "@/schemas";

import {
  getGetAdminMcpUsageSummaryQueryKey,
  useGetAdminMcpUsageSummary,
  useGetAdminMcpUsageTimeseries,
} from "@/client/admin/admin";
import { AppLink } from "@/components/ui/AppLink";
import { Combobox } from "@/components/ui/Combobox";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorCard } from "@/components/ui/ErrorCard";
import { RefreshErrorAlert } from "@/components/ui/RefreshErrorAlert";
import { Select } from "@/components/ui/Select";
import { USAGE_RANGES, rangeStart, type UsageRange } from "@/features/admin/mcpUsage";
import { McpUsageCharts } from "@/features/admin/McpUsageCharts";
import { McpUsageKpis } from "@/features/admin/McpUsageKpis";
import { McpUsageToolTable, type McpUsageSort } from "@/features/admin/McpUsageToolTable";
import { useAllProjects } from "@/features/admin/useAllProjects";
import { getApiErrorMessage } from "@/lib/utils/apiError";

interface AdminMcpUsagePanelProps {
  /** The first page of projects; the panel loads the others when `totalProjects` is larger. */
  projects: ProjectListItem[];
  totalProjects: number;
}

type SourceFilter = NonNullable<GetAdminMcpUsageSummarySource>;

const ALL_PROJECTS = { value: "", label: "All projects" };
const SOURCES: { value: SourceFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "mcp", label: "mcp" },
  { value: "code_mode", label: "code_mode" },
];
const MAX_ROWS = 100;
const LABEL_CLASS = "mb-1 block text-xs text-base-content/80";

/** MCP tool usage of one project or all: totals, charts over time, and a breakdown by tool. */
export function AdminMcpUsagePanel({ projects, totalProjects }: AdminMcpUsagePanelProps) {
  const allProjects = useAllProjects(projects, totalProjects);
  const [projectId, setProjectId] = useState(ALL_PROJECTS.value);
  const [range, setRange] = useState<UsageRange>("7d");
  const [source, setSource] = useState<SourceFilter>("all");
  const [sortBy, setSortBy] = useState<McpUsageSort>("errors");
  const [tool, setTool] = useState<string | null>(null);

  const projectOptions = useMemo(
    () => [
      ALL_PROJECTS,
      ...allProjects.projects.map(({ project_id, name, owner_username }) => ({
        value: project_id,
        label: `${name} (${owner_username})`,
      })),
    ],
    [allProjects.projects],
  );

  // Both requests name the same start, so the charts add up to the totals.
  const scope = {
    since: rangeStart(range, Date.now()),
    ...(projectId !== ALL_PROJECTS.value && { project_id: projectId }),
  };
  const summaryParams = { ...scope, source, limit: MAX_ROWS };
  const summaryQuery = useGetAdminMcpUsageSummary(
    { ...summaryParams, sort_by: sortBy },
    {
      query: {
        // Only a new order keeps the old rows: those of another scope would pass for its own.
        placeholderData: (previousData, previousQuery) =>
          Object.values(GetAdminMcpUsageSummarySortBy).some(
            (sort_by) =>
              previousQuery?.queryHash ===
              hashKey(getGetAdminMcpUsageSummaryQueryKey({ ...summaryParams, sort_by })),
          )
            ? previousData
            : undefined,
      },
    },
  );
  const timeseriesQuery = useGetAdminMcpUsageTimeseries({
    ...scope,
    ...(source !== "all" && { source }),
    ...(tool !== null && { tool }),
  });
  const summary = summaryQuery.data?.data;
  const timeseries = timeseriesQuery.data?.data;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="w-full sm:w-64">
          <label htmlFor="mcp-usage-project" className={LABEL_CLASS}>
            Project
          </label>
          <Combobox
            id="mcp-usage-project"
            options={projectOptions}
            value={projectId}
            onValueChange={(value) => setProjectId(value ?? ALL_PROJECTS.value)}
          />
        </div>
        <div className="w-full sm:w-40">
          <label htmlFor="mcp-usage-range" className={LABEL_CLASS}>
            Time range
          </label>
          <Select
            id="mcp-usage-range"
            options={USAGE_RANGES}
            value={range}
            onValueChange={(value) => {
              const next = USAGE_RANGES.find((option) => option.value === value);
              if (next) setRange(next.value);
            }}
          />
        </div>
        <div className="w-full sm:w-36">
          <label htmlFor="mcp-usage-source" className={LABEL_CLASS}>
            Source
          </label>
          <Select
            id="mcp-usage-source"
            options={SOURCES}
            value={source}
            onValueChange={(value) => {
              const next = SOURCES.find((option) => option.value === value);
              if (next) setSource(next.value);
            }}
          />
        </div>
        <AppLink href="/forum" className="btn sm:ml-auto">
          <MessageSquare data-icon="inline-start" aria-hidden="true" />
          Agent Feedback in Forum
        </AppLink>
      </div>

      {allProjects.isError && (
        <RefreshErrorAlert
          message="Failed to load every project. The project list is incomplete."
          onRetry={() => void allProjects.refetch()}
          retrying={allProjects.isFetching}
        />
      )}

      {summary ? (
        <>
          {summaryQuery.isError && (
            <RefreshErrorAlert
              message="Failed to refresh MCP usage. The numbers below may be out of date."
              onRetry={() => void summaryQuery.refetch()}
              retrying={summaryQuery.isFetching}
            />
          )}
          {summary.totals.call_count === 0 ? (
            <EmptyState
              title="No MCP tool calls"
              description="No calls were counted for this project, time range, and source"
              emoji="chart"
            />
          ) : (
            <div className="space-y-4" aria-busy={summaryQuery.isPlaceholderData}>
              <McpUsageKpis
                totals={summary.totals}
                oversizedThresholdBytes={summary.oversized_threshold_bytes}
              />
              {tool !== null && (
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  Charts show only
                  <span className="badge badge-soft badge-primary gap-1 pr-1">
                    <span className="font-mono">{tool}</span>
                    <button
                      type="button"
                      className="btn btn-ghost btn-circle btn-xs"
                      aria-label={`Clear tool filter ${tool}`}
                      onClick={() => setTool(null)}
                    >
                      <X className="size-3" aria-hidden="true" />
                    </button>
                  </span>
                </div>
              )}
              {timeseriesQuery.isError && timeseries === undefined ? (
                <ErrorCard
                  title="Failed to load usage over time"
                  message={getApiErrorMessage(timeseriesQuery.error, "Unknown error")}
                  onRetry={() => void timeseriesQuery.refetch()}
                  retrying={timeseriesQuery.isFetching}
                />
              ) : (
                <>
                  {timeseriesQuery.isError && (
                    <RefreshErrorAlert
                      message="Failed to refresh usage over time. The charts may be out of date."
                      onRetry={() => void timeseriesQuery.refetch()}
                      retrying={timeseriesQuery.isFetching}
                    />
                  )}
                  <McpUsageCharts timeseries={timeseries} tool={tool} />
                </>
              )}
              <McpUsageToolTable
                items={summary.items}
                totalItems={summary.total_items}
                sortBy={sortBy}
                isSorting={summaryQuery.isPlaceholderData}
                onSortChange={setSortBy}
                selectedTool={tool}
                onToolSelect={setTool}
              />
            </div>
          )}
        </>
      ) : summaryQuery.isError ? (
        <ErrorCard
          title="Failed to load MCP usage"
          message={getApiErrorMessage(summaryQuery.error, "Unknown error")}
          onRetry={() => void summaryQuery.refetch()}
          retrying={summaryQuery.isFetching}
        />
      ) : (
        <div className="flex h-60 items-center justify-center" role="status">
          <span className="loading loading-spinner loading-md" aria-hidden="true" />
          <span className="sr-only">Loading MCP usage</span>
        </div>
      )}
    </div>
  );
}
