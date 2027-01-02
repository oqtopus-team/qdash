import { type ReactNode, useId, useState } from "react";

import { ChevronDown, ChevronRight, TriangleAlert } from "lucide-react";

import { PluginHookControls } from "@/features/admin/PluginHookControls";
import { PluginSection, PluginSectionEmpty } from "@/features/admin/PluginSection";
import { countLabel } from "@/features/metric-scripts/format";
import type { PluginInfo, PluginInfoStatus } from "@/schemas";

type ContributionKey = keyof Pick<
  PluginInfo,
  | "backends"
  | "tasks"
  | "target_planners"
  | "scheduling_policies"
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
  { key: "target_planners", label: "Target planners" },
  { key: "scheduling_policies", label: "Scheduling policies" },
  { key: "hooks", label: "Hooks" },
  { key: "before_hooks", label: "Before-hooks" },
  { key: "routes", label: "Routes" },
  { key: "agent_tools", label: "Agent tools" },
  { key: "exporters", label: "Exporters" },
  { key: "knowledge", label: "Knowledge" },
  { key: "topologies", label: "Topologies" },
];

const STATUS_BADGES: Record<PluginInfoStatus, { badge: string; label: string }> = {
  enabled: { badge: "badge-soft badge-success", label: "Enabled" },
  disabled: { badge: "badge-ghost", label: "Disabled" },
  incompatible: { badge: "badge-soft badge-error", label: "Incompatible" },
  unavailable: { badge: "badge-soft badge-warning", label: "Unavailable" },
  failed: { badge: "badge-soft badge-error", label: "Failed" },
};

/** One line on what a plugin provides. */
function contributionSummary(plugin: PluginInfo): string {
  const { backends } = plugin;
  const lentTasks = plugin.tasks.filter((backend) => !backends.includes(backend));
  const capabilityCount = Object.values(plugin.capabilities).flat().length;
  const counted: [number, string, string?][] = [
    [capabilityCount, "capability", "capabilities"],
    [plugin.topologies.length, "topology", "topologies"],
    [plugin.target_planners.length, "target planner"],
    [plugin.scheduling_policies.length, "scheduling policy", "scheduling policies"],
    [plugin.hooks.length + plugin.before_hooks.length, "hook"],
    [plugin.routes.length, "route"],
    [plugin.agent_tools.length, "agent tool"],
    [plugin.exporters.length, "exporter"],
  ];
  return [
    backends.length > 0
      ? `${backends.length === 1 ? "Backend" : "Backends"}: ${backends.join(", ")}`
      : null,
    lentTasks.length > 0 ? `Tasks for ${lentTasks.join(", ")}` : null,
    ...counted.map(([count, singular, plural]) =>
      count > 0 ? countLabel(count, singular, plural) : null,
    ),
    plugin.knowledge.length > 0 ? "knowledge" : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

/** One line on what a plugin provides, or on why QDash does not use it. */
function pluginSummary(plugin: PluginInfo): string {
  const { status, missing_dependencies: missing, required_sdk_api_version: sdkApi } = plugin;
  if (status === "disabled") return "Turned off in plugins.yaml";
  if (status !== "enabled") {
    if (missing.length > 0) return `Missing ${missing.join(", ")}`;
    if (status === "incompatible" && sdkApi != null) return `Built for SDK API ${sdkApi}`;
    return "Not loaded; see the issues above";
  }
  return contributionSummary(plugin) || "Contributes nothing";
}

/** Names the problems a collapsed row must still hint at; empty when there are none. */
function attentionLabel(plugin: PluginInfo): string {
  const missing = plugin.missing_dependencies.length;
  const warnings = plugin.warnings.length;
  return [
    missing > 0 ? countLabel(missing, "missing dependency", "missing dependencies") : null,
    warnings > 0 ? countLabel(warnings, "warning") : null,
  ]
    .filter(Boolean)
    .join(", ");
}

export function PluginList({ plugins }: { plugins: PluginInfo[] }) {
  return (
    <PluginSection
      title="Installed plugins"
      count={plugins.length}
      description="Select a plugin to see what it contributes"
    >
      {plugins.length === 0 ? (
        <PluginSectionEmpty>No plugins installed</PluginSectionEmpty>
      ) : (
        <ul className="divide-y divide-base-300 overflow-hidden rounded-box border border-base-300 bg-base-100">
          {plugins.map((plugin) => (
            <PluginItem key={plugin.id} plugin={plugin} />
          ))}
        </ul>
      )}
    </PluginSection>
  );
}

function PluginItem({ plugin }: { plugin: PluginInfo }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const { badge, label } = STATUS_BADGES[plugin.status];
  const attention = attentionLabel(plugin);
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <li>
      <div className="relative flex items-center gap-3 px-4 py-3 hover:bg-base-200/50">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <h4 className="min-w-0 text-sm font-medium">
              {/* The button's overlay makes the whole row clickable while its name stays short. */}
              <button
                type="button"
                className="cursor-pointer text-left break-words outline-none after:absolute after:inset-0 focus-visible:after:outline-2 focus-visible:after:-outline-offset-2 focus-visible:after:outline-base-content"
                aria-expanded={open}
                aria-controls={open ? `${id}-details` : undefined}
                aria-describedby={`${id}-status ${id}-summary`}
                onClick={() => setOpen(!open)}
              >
                {plugin.name}
              </button>
            </h4>
            {plugin.version != null ? (
              <span className="text-xs text-base-content/60">v{plugin.version}</span>
            ) : null}
          </div>
          <p id={`${id}-summary`} className="mt-0.5 truncate text-xs text-base-content/60">
            {pluginSummary(plugin)}
          </p>
        </div>
        <div id={`${id}-status`} className="flex shrink-0 items-center gap-2">
          {attention ? (
            <span>
              <TriangleAlert aria-hidden="true" className="size-4 text-warning" />
              <span className="sr-only">{attention}</span>
            </span>
          ) : null}
          <span className={`badge badge-sm ${badge}`}>{label}</span>
        </div>
        <Chevron aria-hidden="true" className="size-4 shrink-0 text-base-content/60" />
      </div>
      {open ? <PluginDetails id={`${id}-details`} plugin={plugin} /> : null}
    </li>
  );
}

function PluginDetails({ id, plugin }: { id: string; plugin: PluginInfo }) {
  const { version, distribution_version: packageVersion, warnings } = plugin;
  const contributions = CONTRIBUTIONS.filter(({ key }) => plugin[key].length > 0);
  const capabilities = Object.entries(plugin.capabilities).filter(([, names]) => names.length > 0);
  // Only a sole backend makes the owner of a capability obvious without naming it.
  const hasSoleBackend =
    plugin.backends.length === 1 &&
    Object.keys(plugin.capabilities).every((backend) => backend === plugin.backends[0]);
  return (
    <div id={id} className="space-y-4 px-4 pt-2 pb-4">
      <DetailList>
        <DetailRow label="Plugin ID">{plugin.id}</DetailRow>
        <DetailRow label="Origin">{plugin.origin}</DetailRow>
        {plugin.required_sdk_api_version != null ? (
          <DetailRow label="SDK API">{plugin.required_sdk_api_version}</DetailRow>
        ) : null}
        {packageVersion != null && packageVersion !== version ? (
          <DetailRow label="Package version">{packageVersion}</DetailRow>
        ) : null}
        {plugin.missing_dependencies.length > 0 ? (
          <DetailRow label="Missing dependencies">
            {plugin.missing_dependencies.join(", ")}
          </DetailRow>
        ) : null}
      </DetailList>

      {contributions.length > 0 || capabilities.length > 0 ? (
        <DetailList>
          {contributions.map(({ key, label }) => (
            <DetailRow key={key} label={label}>
              {plugin[key].join(", ")}
            </DetailRow>
          ))}
          {capabilities.length > 0 ? (
            <DetailRow label="Capabilities">
              {capabilities.map(([backend, names]) => (
                <span key={backend} className="block">
                  {hasSoleBackend ? null : `${backend}: `}
                  {names.join(", ")}
                </span>
              ))}
            </DetailRow>
          ) : null}
        </DetailList>
      ) : (
        <p className="text-xs text-base-content/60">
          {/* Without a version its spec did not load, so what it contributes is unknown. */}
          {version == null ? "Contributions are unknown until it loads" : "Contributes nothing"}
        </p>
      )}

      {warnings.length > 0 ? (
        <ul aria-label="Warnings" className="space-y-1">
          {warnings.map((warning) => (
            <li key={warning} className="flex items-start gap-2 text-xs">
              <TriangleAlert aria-hidden="true" className="size-4 shrink-0 text-warning" />
              <span className="min-w-0 break-words">{warning}</span>
            </li>
          ))}
        </ul>
      ) : null}

      {plugin.status === "enabled" && plugin.hooks.length > 0 ? (
        <PluginHookControls pluginId={plugin.id} />
      ) : null}
    </div>
  );
}

function DetailList({ children }: { children: ReactNode }) {
  return (
    <dl className="grid gap-x-6 gap-y-1.5 text-xs sm:grid-cols-[9rem_minmax(0,1fr)]">{children}</dl>
  );
}

function DetailRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="sm:contents">
      <dt className="text-base-content/60">{label}</dt>
      <dd className="font-mono break-words">{children}</dd>
    </div>
  );
}
