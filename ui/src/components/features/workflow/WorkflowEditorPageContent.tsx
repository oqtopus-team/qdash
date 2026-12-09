"use client";

import { useNavigate } from "@tanstack/react-router";
import { useSearchParams } from "@/hooks/url-state/useSearchParams";
import { useCallback, useState, useEffect, useRef } from "react";
import type { FieldErrors } from "react-hook-form";

import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";

import { useChatDock } from "@/contexts/ChatDockContext";
import { useProject } from "@/contexts/ProjectContext";
import { useExecutionAvailability } from "@/hooks/useExecutionAvailability";
import { useFlowExecutionPlan } from "@/hooks/useFlowExecutionPlan";
import { useToast } from "@/components/ui/Toast";

import { useGetAgentConfig } from "@/client/agent/agent";
import { useGetCurrentUser } from "@/client/auth/auth";
import {
  deleteFlow,
  getListFlowsQueryKey,
  useListFlows,
  listFlowSchedules,
} from "@/client/flow/flow";
import {
  AlertTriangle,
  Archive,
  ArchiveRestore,
  ChevronRight,
  Columns2,
  FileCode,
  FolderOpen,
  Info,
  Minus,
  PanelBottom,
  PanelLeft,
  Pencil,
  Play,
  Save,
  Search,
  Settings,
  Trash2,
  WrapText,
  ZoomIn,
  ZoomOut,
} from "lucide-react";

import { useFirstCalibrationJourney } from "@/components/features/first-calibration/useFirstCalibrationJourney";
import { ArchiveFlowsDialog } from "@/components/features/workflow/ArchiveFlowsDialog";
import { FlowExecuteConfirmModal } from "@/components/features/workflow/FlowExecuteConfirmModal";
import type { FlowPropertiesFormInput } from "@/components/features/workflow/flowMetadataSchema";
import { DiscardChangesDialog } from "@/components/features/workflow/DiscardChangesDialog";
import { useDiscardConfirmation } from "@/components/features/workflow/useDiscardConfirmation";
import type { FlowPropertyField } from "@/components/features/workflow/useFlowDocument";
import { useWorkflowEditorMonaco } from "@/components/features/workflow/useWorkflowEditorMonaco";
import {
  PANE_LABEL,
  type Pane,
  useWorkflowEditorPanes,
} from "@/components/features/workflow/useWorkflowEditorPanes";
import { WorkflowExecutionHelpDialog } from "@/components/features/workflow/WorkflowExecutionHelpDialog";
import { useEditorFlowArchive } from "@/components/features/workflow/editor/useEditorFlowArchive";
import { useWorkflowExecution } from "@/components/features/workflow/editor/useWorkflowExecution";
import {
  DeleteFlowDialog,
  type EditorCommand,
  WorkflowCommandPalette,
  WorkflowPropertiesDialog,
} from "@/components/features/workflow/editor/WorkflowEditorDialogs";
import {
  WorkflowEditorStatusBar,
  WorkflowOutputPanel,
} from "@/components/features/workflow/editor/WorkflowEditorFooter";
import { WorkflowEditorPanes } from "@/components/features/workflow/editor/WorkflowEditorPanes";
import {
  type SidePanel,
  WorkflowEditorSidebar,
} from "@/components/features/workflow/editor/WorkflowEditorSidebar";
import {
  ArchivedFlowBanner,
  type WorkflowEditorActionsProps,
  WorkflowEditorHeader,
  WorkflowEditorMobileActions,
} from "@/components/features/workflow/editor/WorkflowEditorToolbar";
import { WorkflowEditorPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import { createRequestId } from "@/lib/utils/requestId";
import {
  describeFormatProblem,
  FORMAT_DOCUMENT_ACTION,
  formatEditorDocument,
  type FormatRun,
} from "@/lib/pythonFormatter";

/** Input ids of each property field in the side panel and in the properties modal, in form order. */
const PROPERTY_INPUT_IDS: Record<FlowPropertyField, { side: string; modal: string }> = {
  description: { side: "flow-side-description", modal: "flow-description" },
  flow_function_name: { side: "flow-side-entrypoint", modal: "flow-entrypoint" },
  username: { side: "flow-side-username", modal: "flow-username" },
  chip_id: { side: "flow-side-chip-id", modal: "flow-chip-id" },
  tags: { side: "flow-side-tags", modal: "flow-tags" },
  folder: { side: "flow-side-folder", modal: "flow-folder" },
  default_interval: { side: "flow-side-default-interval", modal: "flow-interval" },
};

/**
 * Editor for saved flows: the code in Monaco and its properties in the side panel and the
 * properties modal, per pane in split view. Saving, by button, Cmd/Ctrl+S or the command palette,
 * validates that pane's properties while the editor is unlocked and reveals the first invalid one.
 */
export function WorkflowEditorPageContent({ name: routeName }: { name: string }) {
  const navigate = useNavigate();
  const searchParams = useSearchParams();
  // `?space=<creator>`: the Workflow page opened this editor to browse that creator's tree.
  const initialSpace = searchParams.get("space");
  // `?split=<name>`: the right pane's workflow, carried over when the left pane opens another.
  const initialSplit = searchParams.get("split");
  const queryClient = useQueryClient();
  const toast = useToast();
  const { capture: captureJourneyContext } = useFirstCalibrationJourney();

  const [deleteTarget, setDeleteTarget] = useState<Pane | null>(null);
  const [executeTarget, setExecuteTarget] = useState<Pane | null>(null);
  const [showPropertiesModal, setShowPropertiesModal] = useState(false);
  const [showExecutionHelp, setShowExecutionHelp] = useState(false);
  const [isEditorLocked, setIsEditorLocked] = useState(true);
  const [isSidebarVisible, setIsSidebarVisible] = useState(true);
  const [activeSidePanel, setActiveSidePanel] = useState<SidePanel>("explorer");
  const [showCommandPalette, setShowCommandPalette] = useState(false);
  const [isBottomPanelOpen, setIsBottomPanelOpen] = useState(false);
  const pendingPropertyFocus = useRef<FlowPropertyField | null>(null);
  const [propertyFocusRequest, setPropertyFocusRequest] = useState(0);

  const openSidePanel = (panel: SidePanel) => {
    setActiveSidePanel(panel);
    setIsSidebarVisible(true);
  };

  const discard = useDiscardConfirmation();
  const { confirmDiscard } = discard;
  // Each pane edits and saves its own workflow.
  const {
    primary,
    secondary,
    docs,
    isSplitView,
    // The pane that header actions, Properties, the status bar and the Explorer act on.
    currentPane,
    setActivePane,
    openFlow,
    toggleSplit,
    leaveTo,
    forgetSplitFlow,
  } = useWorkflowEditorPanes({
    routeName,
    initialSplit,
    confirmDiscard,
    onSplitOpened: () => openSidePanel("explorer"),
  });
  const editor = useWorkflowEditorMonaco({
    currentPane,
    onSave: (pane) => savePane(pane),
    onFormatRun: (run) => reportFormatRun(run),
  });
  const { wordWrap, zoomIn, zoomOut, resetZoom, toggleWordWrap } = editor;
  const active = docs[currentPane];
  const ready = active.isReady;
  const name = active.name ?? "";
  const { code, setCode, chipId, isDirty } = active;
  // An archived workflow is read-only: it cannot be edited, saved, run or scheduled.
  const isArchived = active.flow?.is_archived === true;
  const editorLocked = isEditorLocked || isArchived;
  const archive = useEditorFlowArchive();
  // Archiving makes the workflow read-only, so unsaved code or property edits would be stranded.
  const hasUnsavedEdits = isDirty || active.arePropertiesDirty;
  // The run being confirmed belongs to the pane it was opened from.
  const execDoc = executeTarget ? docs[executeTarget] : active;

  // Fetch current user
  const { data: userData } = useGetCurrentUser();

  // A run that fails or is cancelled opens the Output panel.
  const openOutputPanel = useCallback(() => setIsBottomPanelOpen(true), []);
  const execution = useWorkflowExecution({ onRunStopped: openOutputPanel });
  const { executeMutation, cancelMutation } = execution;
  // Post-run Agent triage is offered only when the server's Agent is enabled.
  const { data: agentConfigResponse } = useGetAgentConfig();
  const agentEnabled = agentConfigResponse?.data?.enabled === true;

  // Fetch all flows for sidebar; the Explorer hides archived ones unless asked.
  const { data: flowsData } = useListFlows({ include_archived: true });

  // Fetch schedules for the active workflow
  const { data: schedulesData } = useQuery({
    queryKey: ["flow-schedules", name],
    queryFn: () => listFlowSchedules(name),
    refetchInterval: 10000,
    enabled: Boolean(name),
  });

  const activeSchedules =
    (ready &&
      schedulesData?.data &&
      "schedules" in schedulesData.data &&
      schedulesData.data.schedules?.filter((s) => s.active)) ||
    [];

  // The preview reads the saved source, which is what Execute runs.
  const executionPlan = useFlowExecutionPlan({
    flowName: execDoc.name ?? "",
    chipId: execDoc.chipId,
    sourceVersion: execDoc.flow?.updated_at,
    enabled: executeTarget !== null && execDoc.isReady,
  });

  const availability = useExecutionAvailability(
    { flow_name: execDoc.name ?? "", parameters: { chip_id: execDoc.chipId } },
    Boolean(execDoc.isReady && execDoc.chipId),
  );

  const deleteMutation = useMutation({
    mutationFn: (flowName: string) => deleteFlow(flowName),
    onSuccess: (_response, flowName) => {
      toast.success(`${flowName} deleted successfully!`);
      if (flowName === routeName) {
        void navigate({ href: "/workflow" });
        return;
      }
      // The right pane's workflow is gone; the left pane stays open.
      queryClient.invalidateQueries({ queryKey: getListFlowsQueryKey() });
      queryClient.invalidateQueries({ queryKey: ["flows"] });
      forgetSplitFlow(flowName);
    },
  });

  // Errors shown on this page belong to the project they were made in.
  const { projectId, canEdit } = useProject();
  const resetPrimarySave = primary.resetSave;
  const resetSecondarySave = secondary.resetSave;
  const resetExecute = executeMutation.reset;
  const previousProjectId = useRef(projectId);
  useEffect(() => {
    if (previousProjectId.current === projectId) return;
    previousProjectId.current = projectId;
    resetPrimarySave();
    resetSecondarySave();
    resetExecute();
  }, [projectId, resetPrimarySave, resetSecondarySave, resetExecute]);

  const executeDisabledReason = !execDoc.isReady
    ? execDoc.name
      ? "Loading this workflow…"
      : "Open a workflow in this pane to run it."
    : execDoc.flow?.is_archived === true
      ? "This workflow is archived. Restore it to run it."
      : execDoc.isSaving || deleteMutation.isPending || archive.isPending
        ? "Wait for the current operation to finish."
        : executeMutation.isPending
          ? "Starting this flow…"
          : availability.disabledReason;

  // Tell the chat sidebar what is open here: the active pane's flow and its current text, read
  // when a turn is sent; a proposed edit for that flow lands in the same pane, unlocked.
  const { registerPage, refreshPage } = useChatDock();
  const archivePending = archive.isPending;
  const pageState = useRef({
    routeName,
    name,
    ready,
    isArchived,
    archivePending,
    chipId,
    code,
    isDirty,
    setCode,
  });
  // Written after each commit, never during render; the provider below reads it when a turn is
  // sent, and the chat refreshes the page it shows (it rerenders only when that summary changes).
  useEffect(() => {
    pageState.current = {
      routeName,
      name,
      ready,
      isArchived,
      archivePending,
      chipId,
      code,
      isDirty,
      setCode,
    };
    refreshPage();
  });
  useEffect(
    () =>
      registerPage({
        current: () => {
          const { routeName, name, ready, chipId, code, isDirty } = pageState.current;
          return {
            path: `/workflow/${routeName}`,
            title: `Workflow editor: ${name || routeName}`,
            flow: ready ? { name, chipId: chipId || undefined, code, dirty: isDirty } : undefined,
          };
        },
        applyCode: (next) => {
          // An archived workflow cannot be saved, so a proposal would only leave a stuck draft;
          // the same holds while an archive or restore is still deciding the workflow's state.
          const { ready, isArchived, archivePending } = pageState.current;
          if (!ready || isArchived || archivePending) return false;
          pageState.current.setCode(next);
          setIsEditorLocked(false);
          return true;
        },
      }),
    [registerPage],
  );

  /** Shows a pane's first invalid property, in the open modal or in the side panel, and focuses it. */
  const revealInvalidProperty = (pane: Pane, fieldErrors: FieldErrors<FlowPropertiesFormInput>) => {
    const field = (Object.keys(PROPERTY_INPUT_IDS) as FlowPropertyField[]).find(
      (key) => fieldErrors[key],
    );
    if (!field) return;
    // The properties shown are the active pane's.
    if (isSplitView) setActivePane(pane);
    if (!showPropertiesModal) {
      setActiveSidePanel("properties");
      setIsSidebarVisible(true);
    }
    pendingPropertyFocus.current = field;
    setPropertyFocusRequest((request) => request + 1);
  };

  useEffect(() => {
    const field = pendingPropertyFocus.current;
    if (!field) return;
    pendingPropertyFocus.current = null;
    const ids = PROPERTY_INPUT_IDS[field];
    document.getElementById(showPropertiesModal ? ids.modal : ids.side)?.focus();
  }, [propertyFocusRequest, showPropertiesModal]);

  // Format the pane's draft in its editor and return the text to save: the formatted text, or
  // the draft as written when it cannot be formatted (a syntax error is then reported by the
  // save). A draft edited while the formatter ran is not saved.
  const formatForSave = async (pane: Pane, draft: string): Promise<string | null> => {
    const run = await formatEditorDocument(editor.editorFor(pane), draft);
    if (run.status === "stale") {
      toast.warning("Not saved: the workflow changed while it was being formatted", {
        description: "Save again to save the current text.",
      });
      return null;
    }
    if (run.status === "failed") {
      toast.warning("Saving without formatting", { description: describeFormatProblem(run) });
    }
    return run.text;
  };

  // Save the given pane's workflow; Save buttons and the palette use the active pane. The draft
  // is formatted first, so the editor shows the source that is saved.
  const savePane = (pane: Pane) => {
    if (isEditorLocked || docs[pane].flow?.is_archived === true || docs[pane].isSaving) return;
    docs[pane].save(
      captureJourneyContext(),
      (fieldErrors) => revealInvalidProperty(pane, fieldErrors),
      (draft) => formatForSave(pane, draft),
    );
  };

  // Format Document run from the palette, the context menu or Shift+Alt+F reports here.
  const reportFormatRun = (run: FormatRun) => {
    const problem = describeFormatProblem(run);
    if (problem) toast.error("Could not format the workflow", { description: problem });
  };

  const leaveEditor = () => leaveTo("/workflow");

  const openExecute = () => {
    if (executeDisabledReason) return;
    setExecuteTarget(currentPane);
  };

  // Global keyboard shortcuts
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // Ctrl/Cmd + Shift + P → Command Palette
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key === "p") {
        e.preventDefault();
        setShowCommandPalette(true);
      }
      // Ctrl/Cmd + = → Zoom In
      if ((e.metaKey || e.ctrlKey) && (e.key === "=" || e.key === "+")) {
        e.preventDefault();
        zoomIn();
      }
      // Ctrl/Cmd + - → Zoom Out
      if ((e.metaKey || e.ctrlKey) && e.key === "-") {
        e.preventDefault();
        zoomOut();
      }
      // Ctrl/Cmd + 0 → Reset Zoom
      if ((e.metaKey || e.ctrlKey) && e.key === "0") {
        e.preventDefault();
        resetZoom();
      }
      // Ctrl/Cmd + ` → Toggle Bottom Panel
      if ((e.metaKey || e.ctrlKey) && e.key === "`") {
        e.preventDefault();
        setIsBottomPanelOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [zoomIn, zoomOut, resetZoom]);

  // Command palette actions
  const commands: EditorCommand[] = [
    {
      id: "save",
      label: "Save Flow",
      shortcut: "⌘S",
      icon: Save,
      action: () => savePane(currentPane),
      enabled: !editorLocked && ready,
    },
    {
      id: "toggle-edit",
      label: isEditorLocked ? "Enable Editing" : "Disable Editing",
      shortcut: "",
      icon: Pencil,
      action: () => setIsEditorLocked(!isEditorLocked),
      enabled: !isArchived,
    },
    ...(canEdit
      ? [
          {
            id: "archive",
            label: isArchived ? "Restore Flow" : "Archive Flow",
            shortcut: "",
            icon: isArchived ? ArchiveRestore : Archive,
            action: isArchived ? () => archive.restore(name) : () => archive.requestArchive(name),
            enabled: ready && !archive.isPending && (isArchived || !hasUnsavedEdits),
          },
        ]
      : []),
    {
      id: "execute",
      label: "Execute Flow",
      shortcut: "",
      icon: Play,
      action: openExecute,
      enabled: !executeDisabledReason,
    },
    {
      id: "properties",
      label: "Open Properties",
      shortcut: "",
      icon: Settings,
      action: () => setShowPropertiesModal(true),
      enabled: ready,
    },
    {
      id: "split-view",
      label: isSplitView ? "Close Split Editor" : "Open Split Editor",
      shortcut: "",
      icon: Columns2,
      action: toggleSplit,
      enabled: true,
    },
    {
      id: "toggle-sidebar",
      label: isSidebarVisible ? "Hide Sidebar" : "Show Sidebar",
      shortcut: "",
      icon: PanelLeft,
      action: () => setIsSidebarVisible((prev) => !prev),
      enabled: true,
    },
    {
      id: "toggle-bottom",
      label: isBottomPanelOpen ? "Hide Panel" : "Show Panel",
      shortcut: "⌘`",
      icon: PanelBottom,
      action: () => setIsBottomPanelOpen((prev) => !prev),
      enabled: true,
    },
    {
      id: "focus-explorer",
      label: "Show Explorer",
      shortcut: "",
      icon: FolderOpen,
      action: () => openSidePanel("explorer"),
      enabled: true,
    },
    {
      id: "focus-properties",
      label: "Show Properties",
      shortcut: "",
      icon: Info,
      action: () => openSidePanel("properties"),
      enabled: true,
    },
    {
      id: "toggle-minimap",
      label: "Toggle Minimap",
      shortcut: "",
      icon: FileCode,
      action: editor.toggleMinimap,
      enabled: true,
    },
    {
      id: "toggle-wordwrap",
      label: wordWrap === "on" ? "Disable Word Wrap" : "Enable Word Wrap",
      shortcut: "⌥Z",
      icon: WrapText,
      action: toggleWordWrap,
      enabled: true,
    },
    {
      id: "zoom-in",
      label: "Zoom In",
      shortcut: "⌘+",
      icon: ZoomIn,
      action: zoomIn,
      enabled: true,
    },
    {
      id: "zoom-out",
      label: "Zoom Out",
      shortcut: "⌘-",
      icon: ZoomOut,
      action: zoomOut,
      enabled: true,
    },
    {
      id: "zoom-reset",
      label: "Reset Zoom",
      shortcut: "⌘0",
      icon: Minus,
      action: resetZoom,
      enabled: true,
    },
    {
      id: "go-to-line",
      label: "Go to Line...",
      shortcut: "⌘G",
      icon: ChevronRight,
      action: () => editor.runActiveEditorAction("editor.action.gotoLine"),
      enabled: true,
    },
    {
      id: "find",
      label: "Find and Replace",
      shortcut: "⌘F",
      icon: Search,
      action: () => editor.runActiveEditorAction("actions.find"),
      enabled: true,
    },
    {
      id: "format",
      label: "Format Document",
      shortcut: "⇧⌥F",
      icon: FileCode,
      action: () => editor.runActiveEditorAction(FORMAT_DOCUMENT_ACTION),
      enabled: !editorLocked && ready && !active.isSaving,
    },
  ];

  const deleteDoc = deleteTarget ? docs[deleteTarget] : null;
  const showDeleteConfirm = deleteTarget !== null;
  const handleDelete = () => {
    const pane = deleteTarget;
    setDeleteTarget(null);
    if (pane === "secondary") {
      if (secondary.name) deleteMutation.mutate(secondary.name);
      return;
    }
    // Deleting the left pane's workflow leaves the editor, so a right-pane draft is confirmed.
    confirmDiscard(isSplitView ? [secondary] : [], () => deleteMutation.mutate(routeName));
  };

  // Unsaved draft confirmation before a pane's workflow is replaced, closed or deleted. Both the
  // editor and the load-error view render it, since either can defer an action behind it.
  const discardDialog = (
    <DiscardChangesDialog
      prompt={discard.prompt}
      onConfirm={discard.confirm}
      onDismiss={discard.dismiss}
    />
  );

  if (primary.isLoading) {
    return <WorkflowEditorPageSkeleton />;
  }

  if (primary.error) {
    return (
      <div className="container mx-auto p-6">
        <div className="alert alert-error">
          <AlertTriangle className="h-5 w-5" />
          <div>
            <div className="font-medium">Failed to load flow</div>
            <div className="text-sm">{getApiErrorMessage(primary.error, "Unknown error")}</div>
          </div>
        </div>
        <div className="mt-4 flex flex-wrap gap-2">
          <button onClick={() => navigate({ href: "/workflow" })} className="btn btn-ghost">
            ← Back to Flows
          </button>
          <button
            onClick={() => setDeleteTarget("primary")}
            className="btn btn-error"
            disabled={deleteMutation.isPending}
          >
            <Trash2 data-icon="inline-start" />
            Delete Flow Metadata
          </button>
        </div>
        {deleteMutation.isError && (
          <div className="alert alert-error mt-4">
            <span>
              Failed to delete flow: {getApiErrorMessage(deleteMutation.error, "Unknown error")}
            </span>
          </div>
        )}
        {showDeleteConfirm && (
          <DeleteFlowDialog
            isPending={deleteMutation.isPending}
            onCancel={() => setDeleteTarget(null)}
            onConfirm={handleDelete}
          >
            Are you sure you want to delete <strong>{routeName}</strong>? The source file could not
            be loaded, so this will remove the remaining flow metadata.
          </DeleteFlowDialog>
        )}
        {discardDialog}
      </div>
    );
  }

  const actions: WorkflowEditorActionsProps = {
    ready,
    isEditorLocked: editorLocked,
    isSaving: active.isSaving,
    isDeleting: deleteMutation.isPending,
    isExecuting: executeMutation.isPending,
    isCancelling: cancelMutation.isPending,
    canCancel: execution.canCancel,
    executeDisabledReason,
    onOpenExecutionHelp: () => setShowExecutionHelp(true),
    onOpenProperties: () => setShowPropertiesModal(true),
    onToggleLock: () => {
      if (!isArchived) setIsEditorLocked(!isEditorLocked);
    },
    onExecute: openExecute,
    onCancel: execution.cancelRun,
    onDelete: () => setDeleteTarget(currentPane),
    onSave: () => savePane(currentPane),
    isArchived,
    canArchive: canEdit,
    isArchiving: archive.isPending,
    archiveDisabledReason: hasUnsavedEdits
      ? "Save or discard your changes before archiving."
      : null,
    onArchive: () => archive.requestArchive(name),
    onRestore: () => archive.restore(name),
  };
  const splitPaneLabel = isSplitView ? PANE_LABEL[currentPane] : null;

  return (
    <>
      {/* Fills the page area under the navbar and the guide banner, whatever their height. */}
      <div className="flex h-full min-h-0 flex-col bg-base-300">
        <WorkflowEditorHeader
          {...actions}
          name={name}
          isSidebarVisible={isSidebarVisible}
          splitPaneLabel={splitPaneLabel}
          activeScheduleCount={activeSchedules.length}
          updatedAt={active.flow?.updated_at}
          onToggleSidebar={() => setIsSidebarVisible((prev) => !prev)}
          onLeave={leaveEditor}
        />

        {ready && isArchived && (
          <ArchivedFlowBanner
            archivedAt={active.flow?.archived_at}
            canRestore={canEdit}
            isRestoring={archive.isPending}
            onRestore={() => archive.restore(name)}
          />
        )}

        {[primary, secondary].map((doc) =>
          doc.saveError && doc.name ? (
            <div key={doc.name} className="alert alert-error mx-4 mt-2">
              <span>
                Failed to save {doc.name}: {getApiErrorMessage(doc.saveError, "Unknown error")}
              </span>
            </div>
          ) : null,
        )}

        {deleteMutation.isError && (
          <div className="alert alert-error mx-4 mt-2">
            <span>
              Failed to delete flow: {getApiErrorMessage(deleteMutation.error, "Unknown error")}
            </span>
          </div>
        )}

        {executeMutation.isError && (
          <div className="alert alert-error mx-4 mt-2">
            <span>
              Failed to execute flow: {getApiErrorMessage(executeMutation.error, "Unknown error")}
            </span>
          </div>
        )}

        {executeDisabledReason && (
          <div
            id="flow-execution-availability"
            className="alert mx-4 mt-2 gap-2 border-base-content/10! px-3 py-1.5 text-base-content/70"
            role="status"
          >
            <Info size={16} className="shrink-0 text-base-content/60" aria-hidden="true" />
            <span className="min-w-0">{executeDisabledReason}</span>
          </div>
        )}

        {/* Main Editor Area */}
        <div className="flex min-h-0 flex-1 overflow-hidden mb-4">
          <WorkflowEditorSidebar
            isVisible={isSidebarVisible}
            activePanel={activeSidePanel}
            doc={active}
            isEditorLocked={editorLocked}
            flows={flowsData?.data?.flows ?? []}
            username={userData?.data?.username}
            initialSpace={initialSpace}
            activeScheduleCount={activeSchedules.length}
            splitPaneLabel={splitPaneLabel}
            onOpenPanel={openSidePanel}
            onHide={() => setIsSidebarVisible(false)}
            onOpenCommandPalette={() => setShowCommandPalette(true)}
            onOpenFlow={openFlow}
            onNewFlow={() => leaveTo("/workflow/new")}
            onOpenProperties={() => setShowPropertiesModal(true)}
          />
          <WorkflowEditorPanes
            docs={docs}
            isSplitView={isSplitView}
            currentPane={currentPane}
            editor={editor}
            isEditorLocked={isEditorLocked}
            setActivePane={setActivePane}
            onToggleSplit={toggleSplit}
            onLeave={leaveEditor}
            onOpenProperties={() => setShowPropertiesModal(true)}
          />
        </div>

        {isBottomPanelOpen && (
          <WorkflowOutputPanel
            lastExecutionId={execution.lastExecutionId}
            lastRun={execution.lastRun}
            latestExecution={execution.latestExecution}
            isLocked={execution.isLocked}
            onClose={() => setIsBottomPanelOpen(false)}
          />
        )}

        <WorkflowEditorStatusBar
          editor={editor}
          lineCount={ready ? code.split("\n").length : 0}
          isDirty={isDirty}
          isEditorLocked={editorLocked}
          isBottomPanelOpen={isBottomPanelOpen}
          setIsEditorLocked={(locked) => {
            if (!isArchived) setIsEditorLocked(locked);
          }}
          onToggleBottomPanel={() => setIsBottomPanelOpen((prev) => !prev)}
          onOpenCommandPalette={() => setShowCommandPalette(true)}
        />

        <WorkflowCommandPalette
          open={showCommandPalette}
          onOpenChange={setShowCommandPalette}
          commands={commands}
        />

        <WorkflowEditorMobileActions {...actions} />

        <WorkflowExecutionHelpDialog open={showExecutionHelp} onOpenChange={setShowExecutionHelp} />

        {showPropertiesModal && ready && (
          <WorkflowPropertiesDialog doc={active} onClose={() => setShowPropertiesModal(false)} />
        )}

        {showDeleteConfirm && (
          <DeleteFlowDialog
            isPending={deleteMutation.isPending}
            onCancel={() => setDeleteTarget(null)}
            onConfirm={handleDelete}
          >
            Are you sure you want to delete <strong>{deleteDoc?.name}</strong>? This action cannot
            be undone.
          </DeleteFlowDialog>
        )}

        {archive.archiveTarget && (
          <ArchiveFlowsDialog
            names={[archive.archiveTarget]}
            pending={archive.isArchiving}
            onCancel={archive.cancelArchive}
            onConfirm={archive.confirmArchive}
          />
        )}

        {/* Execute Confirmation Modal: runs the workflow of the pane it was opened from */}
        {executeTarget && execDoc.name && (
          <FlowExecuteConfirmModal
            flowName={execDoc.name}
            username={execDoc.username}
            chipId={execDoc.chipId}
            description={execDoc.description}
            tags={execDoc.tags}
            targetDefaults={execDoc.flow?.target_defaults}
            targetModes={execDoc.flow?.target_modes}
            plan={executionPlan}
            hasUnsavedChanges={execDoc.isDirty}
            disabledReason={executeDisabledReason}
            agentEnabled={agentEnabled}
            onConfirm={(targetOverride, triage) => {
              if (executeDisabledReason || !execDoc.name) return;
              setExecuteTarget(null);
              executeMutation.mutate({
                name: execDoc.name,
                context: captureJourneyContext(),
                data: {
                  // One key per confirmed run: a resent request returns this run instead of
                  // starting another. QDash refuses a key for a run whose chip it cannot tell
                  // before the launch, so a run without a chip sends none and is recorded by
                  // the worker when it starts.
                  ...(execDoc.chipId ? { idempotency_key: createRequestId() } : {}),
                  target_override: targetOverride,
                  ...(triage ? { triage } : {}),
                  parameters: {
                    username: execDoc.username,
                    chip_id: execDoc.chipId,
                    tags: execDoc.tags
                      .split(",")
                      .map((tag) => tag.trim())
                      .filter(Boolean),
                  },
                },
              });
            }}
            onClose={() => setExecuteTarget(null)}
          />
        )}

        {discardDialog}
      </div>
    </>
  );
}
