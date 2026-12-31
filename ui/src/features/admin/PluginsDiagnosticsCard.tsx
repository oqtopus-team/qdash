import { useQueryClient } from "@tanstack/react-query";
import { CircleX, RefreshCw, TriangleAlert } from "lucide-react";

import { getListAdminPluginHooksQueryKey } from "@/client/admin/admin";
import { useListPluginAgentTools, useListPlugins } from "@/client/plugins/plugins";
import { PluginAgentTools } from "@/features/admin/PluginAgentTools";
import { PluginBackendRouting } from "@/features/admin/PluginBackendRouting";
import { PluginList } from "@/features/admin/PluginList";
import { countLabel } from "@/features/metric-scripts/format";
import type { ListPluginsResponse, PluginIssue } from "@/schemas";

/** Summarizes the diagnostics as a status badge class and label. */
function healthSummary(ok: boolean, issues: PluginIssue[]): { badge: string; label: string } {
  if (issues.length === 0) return { badge: "badge-success", label: "Healthy" };
  const errors = issues.filter((issue) => issue.severity === "error").length;
  const warnings = issues.length - errors;
  const counts = [
    errors > 0 ? countLabel(errors, "error") : null,
    warnings > 0 ? countLabel(warnings, "warning") : null,
  ]
    .filter(Boolean)
    .join(", ");
  return { badge: ok ? "badge-warning" : "badge-error", label: `Issues found (${counts})` };
}

/** Admin view of installed plugins, their diagnostics, event delivery, and agent tools. */
export function PluginsDiagnosticsCard() {
  const queryClient = useQueryClient();
  const plugins = useListPlugins();
  const tools = useListPluginAgentTools();
  const report = plugins.data?.data;
  const agentTools = tools.data?.data.tools;
  const isFetching = plugins.isFetching || tools.isFetching;

  const refresh = () => {
    void plugins.refetch();
    void tools.refetch();
    void queryClient.invalidateQueries({ queryKey: getListAdminPluginHooksQueryKey() });
  };

  return (
    <section className="space-y-6" aria-labelledby="plugins-title">
      <h2 id="plugins-title" className="sr-only">
        Plugins
      </h2>

      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          {report ? <StatusSummary report={report} toolCount={agentTools?.length} /> : null}
          <button
            type="button"
            className="btn btn-sm ml-auto"
            onClick={refresh}
            disabled={isFetching}
          >
            <RefreshCw data-icon="inline-start" aria-hidden="true" />
            Refresh
          </button>
        </div>
        {report && plugins.isError ? (
          <div role="alert" className="alert alert-error alert-soft">
            <span>Failed to refresh plugin diagnostics; showing the last loaded results</span>
          </div>
        ) : null}
        {report && report.issues.length > 0 ? <IssueList issues={report.issues} /> : null}
      </div>

      {plugins.isLoading ? (
        <div className="flex h-28 items-center justify-center">
          <span
            role="status"
            className="loading loading-spinner loading-md"
            aria-label="Loading plugins"
          />
        </div>
      ) : !report ? (
        <div role="alert" className="alert alert-error alert-soft">
          <span>Failed to load plugin diagnostics</span>
        </div>
      ) : (
        <>
          <PluginList plugins={report.plugins} />
          <PluginBackendRouting config={report.config} />
        </>
      )}

      <PluginAgentTools tools={agentTools} isLoading={tools.isLoading} isError={tools.isError} />
    </section>
  );
}

type StatusSummaryProps = {
  report: ListPluginsResponse;
  /** Undefined until the agent tools load. */
  toolCount: number | undefined;
};

function StatusSummary({ report, toolCount }: StatusSummaryProps) {
  const { badge, label } = healthSummary(report.ok, report.issues);
  const summary = [
    countLabel(report.plugins.length, "plugin"),
    // An unreadable plugins.yaml leaves the backends unknown rather than empty.
    report.config.load_error
      ? null
      : countLabel(report.config.configured_backends.length, "backend"),
    toolCount === undefined ? null : countLabel(toolCount, "agent tool"),
    `SDK API ${report.installed_sdk_api_version}`,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1">
      <span className={`badge badge-soft badge-sm ${badge}`}>{label}</span>
      <p className="text-xs text-base-content/60">{summary}</p>
    </div>
  );
}

function IssueList({ issues }: { issues: PluginIssue[] }) {
  // Errors make the setup unhealthy, so list them ahead of warnings.
  const sorted = [...issues].sort(
    (a, b) => Number(b.severity === "error") - Number(a.severity === "error"),
  );
  return (
    <ul aria-label="Diagnostics" className="space-y-2">
      {sorted.map((issue, index) => {
        const isError = issue.severity === "error";
        const Icon = isError ? CircleX : TriangleAlert;
        return (
          <li
            key={`${issue.code}-${issue.source ?? ""}-${index}`}
            className={`alert alert-soft items-start ${isError ? "alert-error" : "alert-warning"}`}
          >
            <Icon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
            <div className="min-w-0">
              <p className="text-sm break-words">
                <span className="sr-only">{isError ? "Error: " : "Warning: "}</span>
                {issue.message}
              </p>
              <p className="mt-0.5 text-xs break-all text-base-content/60">
                <span className="font-mono">{issue.code}</span>
                {issue.source ? ` · ${issue.source}` : null}
              </p>
            </div>
          </li>
        );
      })}
    </ul>
  );
}
