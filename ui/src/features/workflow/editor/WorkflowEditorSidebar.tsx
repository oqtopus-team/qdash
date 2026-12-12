import { useState } from "react";

import type { FlowSummary } from "@/schemas";
import {
  Command as CommandIcon,
  FileCode,
  FilePlus2,
  FolderOpen,
  Info,
  Search,
  Settings,
  X,
} from "lucide-react";

import { FlowBackendSelect } from "@/features/workflow/editor/FlowBackendSelect";
import { FlowExplorer } from "@/features/workflow/FlowExplorer";
import { FlowSchedulePanel } from "@/features/workflow/FlowSchedulePanel";
import type { FlowDocument } from "@/features/workflow/useFlowDocument";

export type SidePanel = "explorer" | "properties";

interface WorkflowEditorSidebarProps {
  isVisible: boolean;
  activePanel: SidePanel;
  /** The active pane's workflow, which the Explorer marks and the Properties panel edits. */
  doc: FlowDocument;
  isEditorLocked: boolean;
  flows: readonly FlowSummary[];
  username: string | null | undefined;
  initialSpace: string | null;
  activeScheduleCount: number;
  /** The pane the Explorer opens workflows in, in split view; null outside it. */
  splitPaneLabel: string | null;
  onOpenPanel: (panel: SidePanel) => void;
  onHide: () => void;
  onOpenCommandPalette: () => void;
  onOpenFlow: (name: string) => void;
  onNewFlow: () => void;
  onOpenProperties: () => void;
}

/** The activity bar and the side panel it toggles: the Explorer or the active pane's Properties. */
export function WorkflowEditorSidebar({
  isVisible,
  activePanel,
  doc,
  isEditorLocked,
  flows,
  username,
  initialSpace,
  activeScheduleCount,
  splitPaneLabel,
  onOpenPanel,
  onHide,
  onOpenCommandPalette,
  onOpenFlow,
  onNewFlow,
  onOpenProperties,
}: WorkflowEditorSidebarProps) {
  const [search, setSearch] = useState("");
  const name = doc.name ?? "";

  const sidePanelItems = [
    {
      id: "explorer" as const,
      label: "Explorer",
      icon: FolderOpen,
      count: flows.filter((flow) => flow.is_archived !== true).length,
    },
    {
      id: "properties" as const,
      label: "Properties",
      icon: Info,
      count: activeScheduleCount,
    },
  ];

  return (
    <>
      {/* Activity Bar */}
      <div className="flex w-12 flex-col items-center border-r border-base-300 bg-base-200">
        <div className="flex flex-1 flex-col items-center gap-1 py-2">
          {sidePanelItems.map((item) => {
            const Icon = item.icon;
            const isActive = isVisible && activePanel === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  if (isActive) {
                    onHide();
                  } else {
                    onOpenPanel(item.id);
                  }
                }}
                className={`btn btn-ghost btn-sm btn-square relative ${
                  isActive ? "bg-base-300 text-primary" : "text-base-content/60"
                }`}
                title={item.label}
                aria-label={item.label}
              >
                <Icon size={18} />
                {item.count ? (
                  <span className="absolute right-0 top-0 min-w-4 rounded-full bg-primary px-1 text-xs leading-4 text-primary-content">
                    {item.count > 99 ? "99+" : item.count}
                  </span>
                ) : null}
              </button>
            );
          })}
        </div>
        <div className="flex flex-col items-center gap-1 py-2">
          <button
            type="button"
            onClick={onOpenCommandPalette}
            className="btn btn-ghost btn-sm btn-square text-base-content/60"
            title="Command Palette"
            aria-label="Command Palette"
          >
            <CommandIcon size={18} />
          </button>
        </div>
      </div>

      {/* Side Panel */}
      <div
        className={`flex flex-col overflow-hidden bg-base-200 transition-colors duration-200 ${
          isVisible ? "w-56 min-w-56 border-r border-base-300 sm:w-72 sm:min-w-72" : "w-0 min-w-0"
        }`}
      >
        <div className="flex h-full w-56 min-w-56 flex-col sm:w-72 sm:min-w-72">
          <div className="flex h-9 items-center justify-between border-b border-base-300 px-3">
            <span className="text-xs font-medium text-base-content/60">
              {sidePanelItems.find((item) => item.id === activePanel)?.label}
            </span>
            <button
              type="button"
              onClick={onHide}
              className="btn btn-ghost btn-xs btn-square"
              title="Close panel"
              aria-label="Close panel"
            >
              <X size={12} />
            </button>
          </div>

          {activePanel === "explorer" && (
            <>
              <div className="border-b border-base-300 px-2 py-2">
                <div className="relative">
                  <Search
                    size={12}
                    className="absolute left-2 top-1/2 -translate-y-1/2 text-base-content/40"
                  />
                  <input
                    id="flow-explorer-filter"
                    name="flowExplorerFilter"
                    type="text"
                    placeholder="Filter flows..."
                    className="input input-xs w-full border-base-300 bg-base-300 pl-6 focus:border-primary/50 focus:outline-none"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                  />
                </div>
              </div>
              {splitPaneLabel && (
                <p
                  className="border-b border-base-300 px-3 py-1.5 text-xs text-base-content/60"
                  role="status"
                >
                  Opens in the{" "}
                  <span className="font-medium text-base-content">
                    {splitPaneLabel.toLowerCase()} pane
                  </span>
                </p>
              )}
              <div className="min-h-0 flex-1 py-1">
                <FlowExplorer
                  flows={flows}
                  username={username}
                  currentName={name}
                  isDirty={doc.isDirty}
                  filter={search}
                  initialSpace={initialSpace}
                  onOpen={onOpenFlow}
                />
              </div>
              <div className="border-t border-base-300 p-2">
                <button type="button" onClick={onNewFlow} className="btn btn-primary btn-xs w-full">
                  <FilePlus2 data-icon="inline-start" />
                  New Flow
                </button>
              </div>
            </>
          )}

          {activePanel === "properties" && !doc.isReady && (
            <div className="flex-1 p-3 text-sm text-base-content/60">
              {name ? `Loading ${name}.py…` : "Open a workflow in this pane to see its properties."}
            </div>
          )}

          {activePanel === "properties" && doc.isReady && (
            <SidePropertiesForm
              doc={doc}
              isEditorLocked={isEditorLocked}
              activeScheduleCount={activeScheduleCount}
              onOpenProperties={onOpenProperties}
            />
          )}
        </div>
      </div>
    </>
  );
}

/** The active pane's properties in the side panel; the input ids match `PROPERTY_INPUT_IDS`. */
function SidePropertiesForm({
  doc,
  isEditorLocked,
  activeScheduleCount,
  onOpenProperties,
}: {
  doc: FlowDocument;
  isEditorLocked: boolean;
  activeScheduleCount: number;
  onOpenProperties: () => void;
}) {
  const name = doc.name ?? "";
  const { flowFunctionName, chipId, backend, propertyErrors } = doc;
  return (
    <div className="flex-1 overflow-y-auto p-3">
      <div className="mb-3 rounded border border-base-300 bg-base-100 p-3">
        <div className="flex items-center gap-2">
          <FileCode size={16} className="text-primary" />
          <div className="min-w-0">
            <div className="truncate text-sm font-medium">{name}.py</div>
            <div className="truncate text-xs text-base-content/50">
              {flowFunctionName ? `${flowFunctionName}()` : "No entrypoint set"}
            </div>
          </div>
        </div>
        <div className="mt-3 flex flex-wrap gap-1">
          <span className="badge badge-xs badge-outline">{chipId || "No chip"}</span>
          {backend && (
            <span className="badge badge-xs badge-primary badge-soft" title="Target backend">
              {backend}
            </span>
          )}
          <span className="badge badge-xs badge-outline">{activeScheduleCount} schedules</span>
          <span className={`badge badge-xs ${isEditorLocked ? "badge-ghost" : "badge-warning"}`}>
            {isEditorLocked ? "Read-only" : "Editing"}
          </span>
        </div>
      </div>

      <div className="space-y-3">
        <label className="form-control flex flex-col gap-1">
          <span className="label py-1">
            <span className="label-text text-xs">Description</span>
          </span>
          <textarea
            id="flow-side-description"
            name="flowDescription"
            className="textarea textarea-bordered textarea-sm min-h-20"
            placeholder="Describe your flow..."
            value={doc.description}
            onChange={(e) => doc.setDescription(e.target.value)}
          />
        </label>
        <label className="form-control flex flex-col gap-1">
          <span className="label py-1">
            <span className="label-text text-xs">Entrypoint Function</span>
          </span>
          <input
            id="flow-side-entrypoint"
            name="flowEntrypoint"
            type="text"
            placeholder="simple_flow"
            className="input input-bordered input-sm"
            value={flowFunctionName}
            onChange={(e) => doc.setFlowFunctionName(e.target.value)}
          />
        </label>
        <div className="form-control flex flex-col gap-1">
          <label htmlFor="flow-side-username" className="label py-1">
            <span className="label-text text-xs">Username *</span>
          </label>
          <input
            id="flow-side-username"
            name="flowUsername"
            type="text"
            placeholder="your_username"
            className={`input input-bordered input-sm ${propertyErrors.username ? "input-error" : ""}`}
            aria-invalid={Boolean(propertyErrors.username)}
            aria-describedby={propertyErrors.username ? "flow-side-username-error" : undefined}
            value={doc.username}
            onChange={(e) => doc.setUsername(e.target.value)}
          />
          {propertyErrors.username && (
            <p id="flow-side-username-error" className="text-xs text-error">
              {propertyErrors.username.message}
            </p>
          )}
        </div>
        <label className="form-control flex flex-col gap-1">
          <span className="label py-1">
            <span className="label-text text-xs">Chip ID *</span>
          </span>
          <input
            id="flow-side-chip-id"
            name="flowChipId"
            type="text"
            placeholder="64Qv3"
            className="input input-bordered input-sm"
            value={chipId}
            onChange={(e) => doc.setChipId(e.target.value)}
          />
        </label>
        <div className="form-control flex flex-col gap-1">
          <label htmlFor="flow-side-backend" className="label py-1">
            <span className="label-text text-xs">Backend</span>
          </label>
          <FlowBackendSelect
            id="flow-side-backend"
            name="flowBackend"
            value={backend}
            onChange={doc.setBackend}
          />
        </div>
        <label className="form-control flex flex-col gap-1">
          <span className="label py-1">
            <span className="label-text text-xs">Tags</span>
          </span>
          <input
            id="flow-side-tags"
            name="flowTags"
            type="text"
            placeholder="tag1, tag2, tag3"
            className="input input-bordered input-sm"
            value={doc.tags}
            onChange={(e) => doc.setTags(e.target.value)}
          />
        </label>
        <label className="form-control flex flex-col gap-1">
          <span className="label py-1">
            <span className="label-text text-xs">Folder</span>
          </span>
          <input
            id="flow-side-folder"
            name="flowFolder"
            type="text"
            placeholder="daily/t1"
            className="input input-bordered input-sm"
            value={doc.folder}
            onChange={(e) => doc.setFolder(e.target.value)}
          />
        </label>
        <label className="form-control flex flex-col gap-1">
          <span className="label py-1">
            <span className="label-text text-xs">Default Interval (ns)</span>
          </span>
          <input
            id="flow-side-default-interval"
            name="flowDefaultInterval"
            type="text"
            placeholder="150 * 1024"
            className="input input-bordered input-sm"
            value={doc.defaultInterval}
            onChange={(e) => doc.setDefaultInterval(e.target.value)}
          />
        </label>

        <div className="divider my-1"></div>
        <FlowSchedulePanel flowName={name} archived={doc.flow?.is_archived === true} />
        <div className="divider my-1"></div>

        <button type="button" onClick={onOpenProperties} className="btn btn-outline btn-xs w-full">
          <Settings data-icon="inline-start" />
          Advanced Settings
        </button>
      </div>
    </div>
  );
}
