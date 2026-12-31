import { useId, useState } from "react";

import { ChevronDown, ChevronRight } from "lucide-react";

import { PluginSection, PluginSectionEmpty } from "@/features/admin/PluginSection";
import type { PluginAgentToolInfo } from "@/schemas";

type PluginAgentToolsProps = {
  /** Last loaded tools; undefined until a load succeeds. */
  tools: PluginAgentToolInfo[] | undefined;
  isLoading: boolean;
  isError: boolean;
};

export function PluginAgentTools({ tools, isLoading, isError }: PluginAgentToolsProps) {
  return (
    <PluginSection
      title="Agent tools"
      count={tools?.length}
      description="Tools the enabled plugins give the agent"
    >
      {isLoading ? (
        <div className="flex h-16 items-center justify-center">
          <span
            role="status"
            className="loading loading-spinner loading-sm"
            aria-label="Loading agent tools"
          />
        </div>
      ) : tools === undefined ? (
        <div role="alert" className="alert alert-error alert-soft">
          <span>Failed to load plugin agent tools</span>
        </div>
      ) : (
        <>
          {isError ? (
            <div role="alert" className="alert alert-error alert-soft">
              <span>Failed to refresh plugin agent tools; showing the last loaded tools</span>
            </div>
          ) : null}
          {tools.length === 0 ? (
            <PluginSectionEmpty>No plugin agent tools</PluginSectionEmpty>
          ) : (
            <ul className="divide-y divide-base-300 rounded-box border border-base-300 bg-base-100">
              {tools.map((tool) => (
                <AgentToolItem key={`${tool.plugin_id}/${tool.name}`} tool={tool} />
              ))}
            </ul>
          )}
        </>
      )}
    </PluginSection>
  );
}

function AgentToolItem({ tool }: { tool: PluginAgentToolInfo }) {
  const [open, setOpen] = useState(false);
  const schemaId = useId();
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <li className="px-4 py-3">
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="font-mono text-sm break-all">{tool.name}</span>
            <span className="text-xs break-all text-base-content/60">{tool.plugin_id}</span>
            <span
              className={`badge badge-sm ${tool.read_only ? "badge-ghost" : "badge-soft badge-warning"}`}
            >
              {tool.read_only ? "Read-only" : "Write"}
            </span>
          </div>
          {/* Opening the row also shows a description that does not fit on one line. */}
          <p className={`mt-0.5 text-xs text-base-content/60 ${open ? "break-words" : "truncate"}`}>
            {tool.description}
          </p>
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-xs shrink-0"
          aria-label={`Schema of ${tool.name} from ${tool.plugin_id}`}
          aria-expanded={open}
          aria-controls={open ? schemaId : undefined}
          onClick={() => setOpen(!open)}
        >
          Schema
          <Chevron data-icon="inline-end" aria-hidden="true" />
        </button>
      </div>
      {open ? (
        <pre
          id={schemaId}
          className="mt-3 rounded-box bg-base-200 p-3 font-mono text-xs break-words whitespace-pre-wrap"
        >
          {JSON.stringify(tool.input_schema, null, 2)}
        </pre>
      ) : null}
    </li>
  );
}
