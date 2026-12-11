import { CircleX, RefreshCw, TriangleAlert } from "lucide-react";

import { useListPluginAgentTools, useListPlugins } from "@/client/plugins/plugins";
import type { PluginAgentToolInfo, PluginInfo, PluginIssue, PluginsConfigInfo } from "@/schemas";

type ContributionKey = keyof Pick<
  PluginInfo,
  | "backends"
  | "tasks"
  | "schedulers"
  | "hooks"
  | "before_hooks"
  | "routes"
  | "agent_tools"
  | "exporters"
  | "knowledge"
  | "topologies"
>;

const CONTRIBUTIONS: { key: ContributionKey; label: string }[] = [
  { key: "backends", label: "Backends" },
  { key: "tasks", label: "Adds tasks to" },
  { key: "schedulers", label: "Schedulers" },
  { key: "hooks", label: "Hooks" },
  { key: "before_hooks", label: "Before-hooks" },
  { key: "routes", label: "Routes" },
  { key: "agent_tools", label: "Agent tools" },
  { key: "exporters", label: "Exporters" },
  { key: "knowledge", label: "Knowledge" },
  { key: "topologies", label: "Topologies" },
];

function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

/** Summarizes the diagnostics as a status badge class and label. */
function healthSummary(ok: boolean, issues: PluginIssue[]): { badge: string; label: string } {
  if (issues.length === 0) return { badge: "badge-success", label: "Healthy" };
  const errors = issues.filter((issue) => issue.severity === "error").length;
  const counts = [
    errors > 0 ? plural(errors, "error") : null,
    issues.length - errors > 0 ? plural(issues.length - errors, "warning") : null,
  ]
    .filter(Boolean)
    .join(", ");
  return { badge: ok ? "badge-warning" : "badge-error", label: `Issues found (${counts})` };
}

/** Read-only admin view of installed plugins, their diagnostics, and plugin agent tools. */
export function PluginsDiagnosticsCard() {
  const plugins = useListPlugins();
  const tools = useListPluginAgentTools();
  const report = plugins.data?.data;
  const isFetching = plugins.isFetching || tools.isFetching;

  const refresh = () => {
    void plugins.refetch();
    void tools.refetch();
  };

  return (
    <section className="card card-border bg-base-100" aria-labelledby="plugins-title">
      <div className="card-body gap-5 p-5 sm:p-6">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 id="plugins-title" className="card-title">
              Plugins
            </h2>
            <p className="mt-1 text-sm text-base-content/60">
              Installed qdash.plugins plugins and the problems QDash found loading them
            </p>
            {report ? (
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <span className="badge badge-ghost badge-sm">
                  SDK API <span className="font-mono">{report.sdk_api_version}</span>
                </span>
                <HealthBadge ok={report.ok} issues={report.issues} />
              </div>
            ) : null}
          </div>
          <button type="button" className="btn btn-sm" onClick={refresh} disabled={isFetching}>
            <RefreshCw data-icon="inline-start" aria-hidden="true" />
            Refresh
          </button>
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
            {plugins.isError ? (
              <div role="alert" className="alert alert-error alert-soft">
                <span>Failed to refresh plugin diagnostics; showing the last loaded results</span>
              </div>
            ) : null}
            {report.issues.length > 0 ? <IssueList issues={report.issues} /> : null}
            <DeploymentConfig config={report.config} />
            <PluginList plugins={report.plugins} />
          </>
        )}

        <AgentToolList
          tools={tools.data?.data.tools}
          isLoading={tools.isLoading}
          isError={tools.isError}
        />
      </div>
    </section>
  );
}

function HealthBadge({ ok, issues }: { ok: boolean; issues: PluginIssue[] }) {
  const { badge, label } = healthSummary(ok, issues);
  return <span className={`badge badge-soft badge-sm ${badge}`}>{label}</span>;
}

function IssueList({ issues }: { issues: PluginIssue[] }) {
  // Errors make the setup unhealthy, so list them ahead of warnings.
  const sorted = [...issues].sort(
    (a, b) => Number(b.severity === "error") - Number(a.severity === "error"),
  );
  return (
    <div>
      <h3 className="text-sm font-medium">Diagnostics</h3>
      <ul className="mt-2 space-y-2">
        {sorted.map((issue, index) => {
          const isError = issue.severity === "error";
          const Icon = isError ? CircleX : TriangleAlert;
          return (
            <li
              key={`${issue.code}-${issue.source ?? ""}-${index}`}
              className={`alert alert-soft items-start ${isError ? "alert-error" : "alert-warning"}`}
            >
              <Icon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
              <div className="min-w-0 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{isError ? "Error" : "Warning"}</span>
                  <span className="font-mono text-xs break-all">{issue.code}</span>
                  {issue.source ? (
                    <span className="text-xs break-all text-base-content/70">{issue.source}</span>
                  ) : null}
                </div>
                <p className="mt-1 break-words">{issue.message}</p>
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function DeploymentConfig({ config }: { config: PluginsConfigInfo }) {
  return (
    <div>
      <h3 className="text-sm font-medium">Deployment configuration</h3>
      <p className="text-xs text-base-content/60">
        Backends config/app/plugins.yaml configures and the Prefect work pool that runs each
      </p>
      {config.load_error ? (
        <div className="alert alert-error alert-soft mt-2 items-start">
          <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <div className="min-w-0 text-sm">
            <p className="font-medium">plugins.yaml cannot be loaded</p>
            <p className="mt-1 break-words">{config.load_error}</p>
          </div>
        </div>
      ) : (
        <dl className="mt-2 grid gap-x-4 gap-y-2 rounded-box border border-base-300 p-4 text-sm sm:grid-cols-[max-content_1fr]">
          <div className="contents">
            <dt className="text-xs text-base-content/60 sm:pt-0.5">Default backend</dt>
            <dd>
              {config.default_backend ? (
                <span className="badge badge-ghost badge-sm font-mono">
                  {config.default_backend}
                </span>
              ) : (
                <span className="text-xs text-base-content/60">Not set</span>
              )}
            </dd>
          </div>
          <div className="contents">
            <dt className="text-xs text-base-content/60 sm:pt-0.5">
              Backends ({config.configured_backends.length})
            </dt>
            <dd>
              {config.configured_backends.length === 0 ? (
                <span className="text-xs text-base-content/60">None configured</span>
              ) : (
                <ul className="space-y-1.5">
                  {config.configured_backends.map((backend) => (
                    <BackendPoolItem key={backend} backend={backend} config={config} />
                  ))}
                </ul>
              )}
            </dd>
          </div>
        </dl>
      )}
    </div>
  );
}

function BackendPoolItem({ backend, config }: { backend: string; config: PluginsConfigInfo }) {
  const pool = config.backend_work_pools[backend] ?? config.default_work_pool;
  const isCustom = pool !== config.default_work_pool;
  return (
    <li className="flex flex-wrap items-center gap-2">
      <span className="font-mono break-all">{backend}</span>
      {backend === config.default_backend ? (
        <span className="badge badge-outline badge-sm">Default</span>
      ) : null}
      <span
        className={`badge badge-sm font-mono ${isCustom ? "badge-soft badge-info" : "badge-ghost"}`}
      >
        {pool}
      </span>
      <span className="text-xs text-base-content/60">
        {isCustom ? "Custom work pool" : "Default work pool"}
      </span>
    </li>
  );
}

function PluginList({ plugins }: { plugins: PluginInfo[] }) {
  return (
    <div>
      <h3 className="text-sm font-medium">Installed plugins ({plugins.length})</h3>
      {plugins.length === 0 ? (
        <p className="mt-2 rounded-box border border-base-300 p-4 text-sm text-base-content/60">
          No plugins installed
        </p>
      ) : (
        <ul className="mt-2 space-y-3">
          {plugins.map((plugin) => (
            <PluginItem key={plugin.id} plugin={plugin} />
          ))}
        </ul>
      )}
    </div>
  );
}

function PluginItem({ plugin }: { plugin: PluginInfo }) {
  // knowledge and topologies have server defaults, so the generated schema marks them optional.
  const contributions = CONTRIBUTIONS.map(({ key, label }) => ({
    key,
    label,
    names: plugin[key] ?? [],
  })).filter(({ names }) => names.length > 0);
  return (
    <li className="rounded-box border border-base-300 p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h4 className="text-sm font-medium">{plugin.name}</h4>
          <p className="text-xs text-base-content/60">
            <span className="font-mono break-all">{plugin.id}</span>
            {" · v"}
            {plugin.version}
            {" · SDK API "}
            <span className="font-mono">{plugin.sdk_api_version}</span>
          </p>
          <p className="text-xs break-all text-base-content/60">
            Origin <span className="font-mono">{plugin.origin}</span>
          </p>
        </div>
        <span
          className={`badge badge-soft badge-sm ${plugin.enabled ? "badge-success" : "badge-neutral"}`}
        >
          {plugin.enabled ? "Enabled" : "Disabled"}
        </span>
      </div>
      {contributions.length === 0 ? (
        <p className="mt-3 text-xs text-base-content/60">Contributes nothing</p>
      ) : (
        <dl className="mt-3 grid gap-x-4 gap-y-2 text-sm sm:grid-cols-[max-content_1fr]">
          {contributions.map(({ key, label, names }) => (
            <div key={key} className="contents">
              <dt className="text-xs text-base-content/60 sm:pt-0.5">{label}</dt>
              <dd className="flex flex-wrap gap-1">
                {names.map((name) => (
                  <span key={name} className="badge badge-ghost badge-sm font-mono">
                    {name}
                  </span>
                ))}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </li>
  );
}

type AgentToolListProps = {
  /** Last loaded tools; undefined until a load succeeds. */
  tools: PluginAgentToolInfo[] | undefined;
  isLoading: boolean;
  isError: boolean;
};

function AgentToolList({ tools, isLoading, isError }: AgentToolListProps) {
  return (
    <div>
      <h3 className="text-sm font-medium">Agent tools</h3>
      <p className="text-xs text-base-content/60">Tools the enabled plugins give the agent</p>
      {isLoading ? (
        <div className="flex h-16 items-center justify-center">
          <span
            role="status"
            className="loading loading-spinner loading-sm"
            aria-label="Loading agent tools"
          />
        </div>
      ) : tools === undefined ? (
        <div role="alert" className="alert alert-error alert-soft mt-2">
          <span>Failed to load plugin agent tools</span>
        </div>
      ) : (
        <>
          {isError ? (
            <div role="alert" className="alert alert-error alert-soft mt-2">
              <span>Failed to refresh plugin agent tools; showing the last loaded tools</span>
            </div>
          ) : null}
          <AgentToolItems tools={tools} />
        </>
      )}
    </div>
  );
}

function AgentToolItems({ tools }: { tools: PluginAgentToolInfo[] }) {
  return tools.length === 0 ? (
    <p className="mt-2 rounded-box border border-base-300 p-4 text-sm text-base-content/60">
      No plugin agent tools
    </p>
  ) : (
    <ul className="mt-2 divide-y divide-base-300 rounded-box border border-base-300">
      {tools.map((tool) => (
        <li key={`${tool.plugin_id}/${tool.name}`} className="p-4">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-sm break-all">
              <span className="text-base-content/60">{tool.plugin_id} / </span>
              {tool.name}
            </span>
            <span
              className={`badge badge-soft badge-sm ${tool.read_only ? "badge-info" : "badge-warning"}`}
            >
              {tool.read_only ? "Read-only" : "Write"}
            </span>
          </div>
          <p className="mt-1 text-sm text-base-content/70">{tool.description}</p>
          <details className="mt-2">
            <summary className="cursor-pointer text-xs text-base-content/60">
              Input schema of {tool.name}
            </summary>
            <pre className="mt-2 rounded-box bg-base-200 p-3 font-mono text-xs break-all whitespace-pre-wrap">
              {JSON.stringify(tool.input_schema, null, 2)}
            </pre>
          </details>
        </li>
      ))}
    </ul>
  );
}
