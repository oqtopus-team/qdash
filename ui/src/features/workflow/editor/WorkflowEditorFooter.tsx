import { useFormatForDisplay } from "@tanstack/react-hotkeys";
import type { ExecutionResponseDetail } from "@/schemas";
import { Command as CommandIcon, Lock, Pencil, Terminal, WrapText, X } from "lucide-react";

import { appHotkeys } from "@/lib/appHotkeys";
import type { LastRun } from "@/features/workflow/editor/useWorkflowExecution";
import type { WorkflowEditorMonaco } from "@/features/workflow/editor/WorkflowEditorPanes";

interface WorkflowOutputPanelProps {
  lastExecutionId: string | null;
  lastRun: LastRun | null;
  latestExecution: ExecutionResponseDetail | undefined;
  /** An execution holds the lock, so the last run is in progress. */
  isLocked: boolean;
  onClose: () => void;
}

/** The bottom Output panel: the status of the run started last from this editor. */
export function WorkflowOutputPanel({
  lastExecutionId,
  lastRun,
  latestExecution,
  isLocked,
  onClose,
}: WorkflowOutputPanelProps) {
  return (
    <div className="h-48 shrink-0 border-t border-base-300 bg-base-100 flex flex-col">
      <div className="flex items-center justify-between border-b border-base-300 px-3 py-1">
        <div className="flex items-center gap-1.5 px-2 py-0.5 text-xs font-medium">
          <Terminal size={12} />
          Output
        </div>
        <button type="button" onClick={onClose} className="btn btn-ghost btn-xs btn-square">
          <X size={12} />
        </button>
      </div>
      <div className="flex-1 overflow-y-auto bg-base-300 p-3 font-mono text-xs text-base-content/70">
        {lastExecutionId ? (
          <div className="space-y-1">
            <div className="text-base-content/40">
              <span className="text-info">[info]</span> Flow: {lastRun?.flowName}
            </div>
            <div className="text-base-content/40">
              <span className="text-info">[info]</span> Execution ID: {lastExecutionId}
            </div>
            <div className="text-base-content/40">
              <span className="text-info">[info]</span> Chip: {lastRun?.chipId} | User:{" "}
              {lastRun?.username}
            </div>
            {latestExecution?.status === "failed" ? (
              <div className="space-y-1 text-error">
                <div>[failed] Execution failed.</div>
                {latestExecution.message && <div>{latestExecution.message}</div>}
              </div>
            ) : latestExecution?.status === "cancelled" ? (
              <div className="space-y-1 text-warning">
                <div>[cancelled] Execution was cancelled.</div>
                {latestExecution.message && <div>{latestExecution.message}</div>}
              </div>
            ) : latestExecution?.status === "completed" ? (
              <div>
                <span className="text-success">[done]</span> Execution completed.
              </div>
            ) : latestExecution?.status === "cancelling" ? (
              <div>
                <span className="text-warning">[cancelling]</span> Cancelling execution...
              </div>
            ) : isLocked ? (
              <div>
                <span className="text-warning">[running]</span> Execution in progress...
              </div>
            ) : (
              <div>
                <span className="text-info">[pending]</span> Waiting for execution status...
              </div>
            )}
          </div>
        ) : (
          <div className="flex h-full items-center justify-center text-base-content/30">
            <div className="text-center">
              <Terminal size={24} className="mx-auto mb-2 opacity-50" />
              <div>No execution output yet.</div>
              <div className="mt-1 text-xs">Execute a flow to see output here.</div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

interface WorkflowEditorStatusBarProps {
  editor: WorkflowEditorMonaco;
  /** Lines in the active pane's draft, or 0 when no workflow is ready there. */
  lineCount: number;
  isDirty: boolean;
  isEditorLocked: boolean;
  isBottomPanelOpen: boolean;
  setIsEditorLocked: (locked: boolean) => void;
  onToggleBottomPanel: () => void;
  onOpenCommandPalette: () => void;
}

/** The status bar: the active editor's cursor, selection, zoom, lock and panel toggles. */
export function WorkflowEditorStatusBar({
  editor,
  lineCount,
  isDirty,
  isEditorLocked,
  isBottomPanelOpen,
  setIsEditorLocked,
  onToggleBottomPanel,
  onOpenCommandPalette,
}: WorkflowEditorStatusBarProps) {
  const { cursorPosition, selection, wordWrap } = editor;
  const formatForDisplay = useFormatForDisplay();
  return (
    <div className="flex items-center justify-between px-2 py-1 bg-primary text-primary-content text-xs select-none">
      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={() => editor.runActiveEditorAction("editor.action.gotoLine")}
          className="hover:bg-primary-content/20 px-1.5 py-0.5 rounded transition-colors cursor-pointer"
          title={`Go to Line (${formatForDisplay("Control+G")})`}
        >
          Ln {cursorPosition.line}, Col {cursorPosition.column}
        </button>
        {selection.chars > 0 && (
          <span className="hidden sm:inline-block px-1.5 py-0.5 bg-primary-content/10 rounded">
            {selection.lines > 1 ? `${selection.lines} lines, ` : ""}
            {selection.chars} selected
          </span>
        )}
        <span className="hidden sm:inline-block px-1.5 py-0.5">Spaces: 4</span>
        <span className="px-1.5 py-0.5">Python</span>
        <span className="px-1.5 py-0.5">UTF-8</span>
        {isDirty && (
          <span className="hidden sm:inline-block px-1.5 py-0.5 opacity-80">● Modified</span>
        )}
      </div>
      <div className="flex items-center gap-1">
        <span className="px-1.5 py-0.5">{lineCount} lines</span>
        <button
          type="button"
          onClick={editor.toggleWordWrap}
          className={`hover:bg-primary-content/20 px-1.5 py-0.5 rounded transition-colors cursor-pointer hidden sm:flex items-center gap-1 ${wordWrap === "off" ? "opacity-50" : ""}`}
          title={`Toggle Word Wrap (${formatForDisplay("Alt+Z")})`}
        >
          <WrapText size={10} />
        </button>
        <button
          type="button"
          onClick={onToggleBottomPanel}
          className={`hover:bg-primary-content/20 px-1.5 py-0.5 rounded transition-colors cursor-pointer hidden sm:flex items-center gap-1 ${isBottomPanelOpen ? "" : "opacity-60"}`}
          title={`Toggle Panel (${formatForDisplay(appHotkeys["workflow.togglePanel"].defaultHotkey)})`}
        >
          <Terminal size={10} />
        </button>
        {editor.isZoomed && (
          <button
            type="button"
            onClick={editor.resetZoom}
            className="hover:bg-primary-content/20 px-1.5 py-0.5 rounded transition-colors cursor-pointer hidden sm:block"
            title={`Reset Zoom (${formatForDisplay(appHotkeys["workflow.zoomReset"].defaultHotkey)})`}
          >
            {editor.zoomPercent}%
          </button>
        )}
        {isEditorLocked ? (
          <button
            type="button"
            onClick={() => setIsEditorLocked(false)}
            className="hover:bg-primary-content/20 px-1.5 py-0.5 rounded transition-colors cursor-pointer hidden sm:flex items-center gap-1 opacity-80"
            title="Click to enable editing"
          >
            <Lock size={10} /> Read-only
          </button>
        ) : (
          <button
            type="button"
            onClick={() => setIsEditorLocked(true)}
            className="hover:bg-primary-content/20 px-1.5 py-0.5 rounded transition-colors cursor-pointer hidden sm:flex items-center gap-1"
            title="Click to lock editor"
          >
            <Pencil size={10} /> Editing
          </button>
        )}
        <button
          type="button"
          onClick={onOpenCommandPalette}
          className="hover:bg-primary-content/20 px-1.5 py-0.5 rounded transition-colors cursor-pointer hidden sm:flex items-center gap-1 opacity-70 hover:opacity-100"
          title="Command Palette"
        >
          <CommandIcon size={10} />
          <span>{formatForDisplay(appHotkeys["workflow.commandPalette"].defaultHotkey)}</span>
        </button>
      </div>
    </div>
  );
}
