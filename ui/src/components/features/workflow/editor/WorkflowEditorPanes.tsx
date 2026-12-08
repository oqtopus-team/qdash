"use client";

import { lazyComponent } from "@/lib/lazyComponent";

import { AlertTriangle, ChevronRight, Columns2, FolderOpen } from "lucide-react";
import { Panel, Group as PanelGroup, Separator as PanelResizeHandle } from "react-resizable-panels";

import type { FlowDocument } from "@/components/features/workflow/useFlowDocument";
import {
  EDITOR_OPTIONS,
  type useWorkflowEditorMonaco,
} from "@/components/features/workflow/useWorkflowEditorMonaco";
import { PANE_LABEL, type Pane } from "@/components/features/workflow/useWorkflowEditorPanes";
import { getApiErrorMessage } from "@/lib/utils/apiError";

// Monaco Editor is only available on client side
const Editor = lazyComponent(() => import("@monaco-editor/react"));

export type WorkflowEditorMonaco = ReturnType<typeof useWorkflowEditorMonaco>;

interface WorkflowEditorPanesProps {
  docs: Record<Pane, FlowDocument>;
  isSplitView: boolean;
  currentPane: Pane;
  editor: WorkflowEditorMonaco;
  isEditorLocked: boolean;
  setActivePane: (pane: Pane) => void;
  onToggleSplit: () => void;
  onLeave: () => void;
  onOpenProperties: () => void;
}

/**
 * The editor area: the tab bar, the active pane's breadcrumbs, and one Monaco editor, or two side
 * by side in split view.
 */
export function WorkflowEditorPanes({
  docs,
  isSplitView,
  currentPane,
  editor,
  isEditorLocked,
  setActivePane,
  onToggleSplit,
  onLeave,
  onOpenProperties,
}: WorkflowEditorPanesProps) {
  const active = docs[currentPane];
  const ready = active.isReady;
  const name = active.name ?? "";
  const { chipId, flowFunctionName } = active;

  // One Monaco editor per pane, each bound to its own workflow's draft.
  const renderEditor = (pane: Pane) => {
    const doc = docs[pane];
    // An archived workflow stays read-only whatever the lock says.
    const readOnly = isEditorLocked || doc.flow?.is_archived === true;
    return (
      <Editor
        // A new workflow in the pane gets a fresh editor, so undo never reaches another's text.
        key={`${pane}:${doc.name}`}
        height="100%"
        language="python"
        theme="vs-dark"
        value={doc.code}
        onChange={(value) => doc.setCode(value || "")}
        onMount={editor.handleMount[pane]}
        options={{
          ...EDITOR_OPTIONS,
          fontSize: editor.fontSize,
          wordWrap: editor.wordWrap,
          readOnly,
          domReadOnly: readOnly,
        }}
      />
    );
  };

  const renderPaneBody = (pane: Pane) => {
    const doc = docs[pane];
    if (doc.isReady) return renderEditor(pane);
    if (doc.error) {
      return (
        <div className="p-4">
          <div className="alert alert-error">
            <AlertTriangle className="h-5 w-5" aria-hidden="true" />
            <span>
              Failed to load {doc.name}: {getApiErrorMessage(doc.error, "Unknown error")}
            </span>
          </div>
        </div>
      );
    }
    return (
      <div className="flex h-full items-center justify-center p-6 text-center text-sm text-base-content/60">
        {doc.name ? (
          <span className="flex items-center gap-2">
            <span className="loading loading-spinner loading-sm" aria-hidden="true" />
            Loading {doc.name}.py…
          </span>
        ) : (
          <div>
            <FolderOpen size={24} className="mx-auto mb-2 opacity-60" aria-hidden="true" />
            <p>Select a workflow in the Explorer to open it in this pane.</p>
          </div>
        )}
      </div>
    );
  };

  // A split pane: a header naming its workflow, then its editor. Clicking or focusing a pane
  // makes it the one that Save, Execute, Properties and the Explorer act on.
  const renderPane = (pane: Pane) => {
    const doc = docs[pane];
    const isActive = currentPane === pane;
    const fileName = doc.name ? `${doc.name}.py` : "No workflow";
    return (
      <section
        className="flex h-full min-w-0 flex-col"
        aria-label={`${PANE_LABEL[pane]} editor: ${fileName}`}
        onMouseDownCapture={() => setActivePane(pane)}
        onFocusCapture={() => setActivePane(pane)}
      >
        <button
          type="button"
          onClick={() => setActivePane(pane)}
          aria-pressed={isActive}
          title={
            isActive
              ? `${PANE_LABEL[pane]} pane (active)`
              : `Activate ${PANE_LABEL[pane].toLowerCase()} pane`
          }
          className={`relative flex h-8 shrink-0 items-center gap-2 border-b border-base-300 px-3 text-left text-xs ${
            isActive ? "bg-base-300 text-base-content" : "bg-base-200 text-base-content/60"
          }`}
        >
          {isActive && <span className="absolute inset-x-0 top-0 h-0.5 bg-primary" />}
          <span className="text-info">py</span>
          <span className="truncate font-medium">{fileName}</span>
          {doc.isDirty && (
            <span
              className="h-2 w-2 shrink-0 rounded-full bg-base-content/60"
              title="Unsaved changes"
            />
          )}
        </button>
        <div className="min-h-0 flex-1">{renderPaneBody(pane)}</div>
      </section>
    );
  };

  return (
    <div className="flex-1 flex flex-col min-w-0">
      {/* Tab Bar */}
      <div className="flex items-end bg-base-200 border-b border-base-300 h-9">
        {!isSplitView && (
          <div className="h-full px-4 text-sm font-medium flex items-center gap-2 border-r border-base-300 bg-base-300 text-base-content relative">
            <span className="absolute top-0 left-0 right-0 h-0.5 bg-primary" />
            <span className="text-info">py</span>
            {name}.py
            {active.isDirty && (
              <span className="w-2 h-2 rounded-full bg-base-content/60" title="Unsaved changes" />
            )}
          </div>
        )}
        {/* Split View Toggle */}
        <div className="ml-auto flex items-center px-2 h-full">
          <button
            type="button"
            onClick={onToggleSplit}
            className={`btn btn-xs btn-ghost ${isSplitView ? "text-primary" : "text-base-content/50"}`}
            title={isSplitView ? "Close split editor" : "Open split editor"}
            aria-label={isSplitView ? "Close split editor" : "Open split editor"}
          >
            <Columns2 size={14} />
          </button>
        </div>
      </div>

      {/* Breadcrumbs: the active pane's workflow */}
      <div className="flex items-center gap-1 px-3 py-1 bg-base-300/50 border-b border-base-300 text-xs text-base-content/50">
        <span className="hover:text-base-content cursor-pointer" onClick={onLeave}>
          workflows
        </span>
        <ChevronRight size={10} />
        <span
          className="hover:text-base-content cursor-pointer"
          onClick={() => ready && onOpenProperties()}
        >
          {(ready && chipId) || "chip"}
        </span>
        <ChevronRight size={10} />
        <span className="text-base-content/80">{name ? `${name}.py` : "No workflow"}</span>
        {ready && flowFunctionName && (
          <>
            <ChevronRight size={10} />
            <span className="text-base-content/60">{flowFunctionName}()</span>
          </>
        )}
      </div>

      {/* Tab Content */}
      {isSplitView ? (
        <PanelGroup orientation="horizontal" style={{ flex: 1, minWidth: 0, overflow: "hidden" }}>
          <Panel defaultSize="50%" minSize="20%" style={{ overflow: "hidden", minWidth: 0 }}>
            {renderPane("primary")}
          </Panel>
          <PanelResizeHandle className="w-1 bg-base-300 hover:bg-primary/50 transition-colors cursor-col-resize" />
          <Panel defaultSize="50%" minSize="20%" style={{ overflow: "hidden", minWidth: 0 }}>
            {renderPane("secondary")}
          </Panel>
        </PanelGroup>
      ) : (
        renderEditor("primary")
      )}
    </div>
  );
}
