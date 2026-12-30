import { TriangleAlert } from "lucide-react";

import type { PluginInfo, PluginInfoStatus } from "@/schemas";

import { PluginHookControls } from "./PluginHookControls";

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

const STATUS_BADGES: Record<PluginInfoStatus, { badge: string; label: string }> = {
  enabled: { badge: "badge-success", label: "Enabled" },
  disabled: { badge: "badge-neutral", label: "Disabled" },
  incompatible: { badge: "badge-error", label: "Incompatible" },
  unavailable: { badge: "badge-warning", label: "Unavailable" },
  failed: { badge: "badge-error", label: "Failed" },
};

export function PluginList({ plugins }: { plugins: PluginInfo[] }) {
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
  const { status, version, distribution_version: packageVersion } = plugin;
  const { badge, label } = STATUS_BADGES[status];
  // A plugin whose spec did not load has no version, and what it contributes is unknown. A
  // plugin with an incompatible manifest loaded, so its contributions are still listed.
  const notLoaded = status !== "enabled" && status !== "disabled" && version == null;
  const contributions = CONTRIBUTIONS.map(({ key, label: contributionLabel }) => ({
    key,
    label: contributionLabel,
    names: plugin[key],
  })).filter(({ names }) => names.length > 0);
  const capabilities = Object.entries(plugin.capabilities).filter(([, names]) => names.length > 0);
  const missing = plugin.missing_dependencies;
  const warnings = plugin.warnings;
  return (
    <li className="rounded-box border border-base-300 p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h4 className="text-sm font-medium">{plugin.name}</h4>
          <p className="text-xs text-base-content/60">
            <span className="font-mono break-all">{plugin.id}</span>
            {version != null ? ` · v${version}` : null}
            {packageVersion != null && packageVersion !== version
              ? ` · package v${packageVersion}`
              : null}
            {plugin.required_sdk_api_version != null ? (
              <>
                {" · SDK API "}
                <span className="font-mono">{plugin.required_sdk_api_version}</span>
              </>
            ) : null}
          </p>
          <p className="text-xs break-all text-base-content/60">
            Origin <span className="font-mono">{plugin.origin}</span>
          </p>
        </div>
        <span className={`badge badge-soft badge-sm ${badge}`}>{label}</span>
      </div>
      {notLoaded ? (
        <p className="mt-3 text-xs text-base-content/60">
          Not loaded; the diagnostics above say why
        </p>
      ) : contributions.length === 0 ? (
        <p className="mt-3 text-xs text-base-content/60">Contributes nothing</p>
      ) : null}
      {contributions.length > 0 || capabilities.length > 0 || missing.length > 0 ? (
        <dl className="mt-3 grid gap-x-4 gap-y-2 text-sm sm:grid-cols-[max-content_1fr]">
          {contributions.map(({ key, label: contributionLabel, names }) => (
            <NameRow key={key} label={contributionLabel} names={names} />
          ))}
          {capabilities.length > 0 ? (
            <NameRow
              label="Capabilities"
              names={capabilities.flatMap(([backend, names]) =>
                names.map((name) => `${backend}: ${name}`),
              )}
            />
          ) : null}
          {missing.length > 0 ? (
            <NameRow
              label="Missing dependencies"
              names={missing}
              badge="badge-soft badge-warning"
            />
          ) : null}
        </dl>
      ) : null}
      {warnings.length > 0 ? (
        <div className="mt-3">
          <p className="text-xs text-base-content/60">Warnings</p>
          <ul className="mt-1 space-y-1">
            {warnings.map((warning) => (
              <li key={warning} className="flex items-start gap-2 text-sm">
                <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warning" />
                <span className="min-w-0 break-words">{warning}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {status === "enabled" && plugin.hooks.length > 0 ? (
        <PluginHookControls pluginId={plugin.id} />
      ) : null}
    </li>
  );
}

function NameRow({
  label,
  names,
  badge = "badge-ghost",
}: {
  label: string;
  names: string[];
  badge?: string;
}) {
  return (
    <div className="contents">
      <dt className="text-xs text-base-content/60 sm:pt-0.5">{label}</dt>
      <dd className="flex flex-wrap gap-1">
        {names.map((name) => (
          <span key={name} className={`badge badge-sm font-mono ${badge}`}>
            {name}
          </span>
        ))}
      </dd>
    </div>
  );
}
