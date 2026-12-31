import { CircleX } from "lucide-react";

import { PluginSection, PluginSectionEmpty } from "@/features/admin/PluginSection";
import type { PluginsConfigInfo } from "@/schemas";

/** Which Prefect work pool runs each backend that plugins.yaml configures. */
export function PluginBackendRouting({ config }: { config: PluginsConfigInfo }) {
  return (
    <PluginSection
      title="Backend routing"
      count={config.load_error ? undefined : config.configured_backends.length}
      description="The Prefect work pool that runs each configured backend"
    >
      {config.load_error ? (
        <div className="alert alert-error alert-soft items-start">
          <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <div className="min-w-0 text-sm">
            <p className="font-medium">plugins.yaml could not be loaded</p>
            <p className="mt-1 break-words">{config.load_error}</p>
          </div>
        </div>
      ) : (
        <BackendTable config={config} />
      )}
    </PluginSection>
  );
}

function BackendTable({ config }: { config: PluginsConfigInfo }) {
  const {
    configured_backends: backends,
    default_backend: defaultBackend,
    default_work_pool: defaultPool,
  } = config;
  return (
    <>
      {backends.length === 0 ? (
        <PluginSectionEmpty>No backends configured</PluginSectionEmpty>
      ) : (
        <div className="overflow-x-auto rounded-box border border-base-300 bg-base-100">
          <table className="table" aria-label="Backend routing">
            <thead>
              <tr>
                <th scope="col">Backend</th>
                <th scope="col">Work pool</th>
              </tr>
            </thead>
            <tbody>
              {backends.map((backend) => {
                const pool = config.backend_work_pools[backend] ?? defaultPool;
                return (
                  <tr key={backend}>
                    <td>
                      <span className="font-mono">{backend}</span>
                      {backend === defaultBackend ? (
                        <span className="badge badge-ghost badge-sm ml-2">Default</span>
                      ) : null}
                    </td>
                    <td>
                      <span className="font-mono">{pool}</span>
                      {pool !== defaultPool ? (
                        <span className="ml-2 text-xs text-base-content/60">Custom</span>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {/* The table marks a configured default, so only the other cases need a note. */}
      {!defaultBackend ? (
        <p className="text-xs text-base-content/60">No default backend set</p>
      ) : !backends.includes(defaultBackend) ? (
        <p className="text-xs text-base-content/60">
          Default backend <span className="font-mono">{defaultBackend}</span> is not configured
        </p>
      ) : null}
    </>
  );
}
