import { useCallback, useEffect, useMemo, useState } from "react";

import { useNavigate } from "@tanstack/react-router";

import { useQueryClient } from "@tanstack/react-query";

import {
  getGetDashboardQueryKey,
  getListDashboardsQueryKey,
  useCreateDashboard,
  useDeleteDashboard,
  useDuplicateDashboard,
  useGetDashboard,
  useUpdateDashboard,
} from "@/client/dashboard/dashboard";
import type {
  DashboardResponse,
  DashboardUpdateRequest,
  DashboardPanelResponse,
  PanelLayoutModel,
  TemplatePreviewPanel,
} from "@/schemas";
import { ChipSelector } from "@/components/selectors/ChipSelector";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { PageContainer } from "@/components/ui/PageContainer";
import { useToast } from "@/components/ui/Toast";
import { useOptionalChatDock } from "@/contexts/ChatDockContext";
import { useProject } from "@/contexts/ProjectContext";
import { useFeatureAvailability } from "@/contexts/RuntimeCapabilitiesContext";
import { useDashboardUrlState } from "@/hooks/url-state/useDashboardUrlState";
import { getApiErrorMessage, getApiErrorStatus } from "@/lib/utils/apiError";
import { useChipTopologyId, useDefaultChipId } from "@/features/metric-scripts/useChipTopology";

import {
  EMPTY_NEW_DASHBOARD,
  type NewDashboardMeta,
  parseDashboardDraft,
  toPanelModel,
} from "./dashboardDraft";
import { DashboardEditToolbar } from "./DashboardEditToolbar";
import { DashboardFormDialog, type DashboardFormValues } from "./DashboardFormDialog";
import { DashboardGrid } from "./DashboardGrid";
import { DashboardHeader } from "./DashboardHeader";
import {
  CannotCreateState,
  DashboardEmptyState,
  DashboardSkeleton,
  LoadFailedState,
  NotFoundState,
} from "./DashboardPageStates";
import { DashboardPanelCard, type PanelCommand } from "./DashboardPanelCard";
import { DashboardTemplatePreview } from "./DashboardTemplatePreview";
import { nextPanelLayout, sortPanels } from "./layout";
import { type PanelDraft, PanelEditorDialog } from "./PanelEditorDialog";
import {
  applyLayoutCommit,
  applyPanelCommand,
  newPanelId,
  panelsEqual,
} from "./panelDraftCommands";
import { SharingBlockedDialog } from "./SharingBlockedDialog";
import { useDashboardAgentBridge } from "./useDashboardAgentBridge";
import { useDashboardSharing } from "./useDashboardSharing";
import { useTemplatePreview } from "./useTemplatePreview";

type PendingConfirm = "leave-edit" | "delete" | null;

function ignorePanelCommand() {}

/**
 * One dashboard: its panels on a 12-column grid, with an owner-only edit mode. With
 * no `dashboardId` it is a new dashboard that exists only as a local draft until Save
 * creates it. The draft is shared with the Agent panel, which can propose a new draft; the
 * user applies a proposal to the draft and saves it here.
 */
export function DashboardPageContent({ dashboardId }: { dashboardId: string | null }) {
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  const { canEdit } = useProject();
  const dock = useOptionalChatDock();
  const isNew = dashboardId === null;
  // Mutations of the stored dashboard run only once it exists.
  const storedId = dashboardId ?? "";

  const dashboardQuery = useGetDashboard(dashboardId ?? "", {
    query: { enabled: !isNew },
  });
  const dashboard = isNew ? undefined : dashboardQuery.data?.data;
  const updateMutation = useUpdateDashboard();
  const createMutation = useCreateDashboard();
  const duplicateMutation = useDuplicateDashboard();
  const deleteMutation = useDeleteDashboard();

  // A new dashboard's name, description, default chip and starter template.
  const [newMeta, setNewMeta] = useState<NewDashboardMeta>(EMPTY_NEW_DASHBOARD);
  // Set once Save created the dashboard, so leaving for it does not warn.
  const [created, setCreated] = useState(false);
  const [nameMissing, setNameMissing] = useState(false);

  // Chip override for this view only; it never changes the stored default. A new
  // dashboard's chip is its default chip, saved with it.
  const { chipParam, setChipParam } = useDashboardUrlState();
  const newestChipId = useDefaultChipId();
  const chipId = isNew
    ? newMeta.chip_id || newestChipId
    : chipParam || dashboard?.chip_id || newestChipId;
  const topologyId = useChipTopologyId(chipId);

  const mayEdit = canEdit && (isNew || !!dashboard?.can_edit);
  const [editing, setEditing] = useState(isNew);
  // Panels keep the response's script annotations so a draft can show "newer revision" badges.
  const [draft, setDraft] = useState<DashboardPanelResponse[]>([]);
  // The stored version the draft is based on; a panel save is refused (409) once it is stale,
  // and the draft stays so the user can keep or copy their edits.
  const [draftVersion, setDraftVersion] = useState<number | null>(null);
  const [editorPanelId, setEditorPanelId] = useState<string | null>(null);
  const [editorOpen, setEditorOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsError, setSettingsError] = useState<string | null>(null);
  const [pendingConfirm, setPendingConfirm] = useState<PendingConfirm>(null);

  const savedPanels = useMemo(() => dashboard?.panels ?? [], [dashboard?.panels]);
  const panels = editing ? draft : savedPanels;
  const orderedPanels = useMemo(() => sortPanels(panels), [panels]);
  const dirty = isNew
    ? !created &&
      (draft.length > 0 || JSON.stringify(newMeta) !== JSON.stringify(EMPTY_NEW_DASHBOARD))
    : editing && !panelsEqual(draft, savedPanels);
  const {
    addsScripts,
    pendingTemplate,
    templatePreviewQuery,
    templatePreview,
    starterScripts,
    previewPanels,
  } = useTemplatePreview(
    isNew && canEdit,
    isNew && draft.length === 0 && newMeta.template_id ? newMeta.template_id : null,
  );

  // Creating a template's starter script validates it on the server.
  const runner = useFeatureAvailability("metric_script_runner");
  const saveBlocked =
    runner.available || addsScripts === false
      ? null
      : addsScripts
        ? runner.reason
        : `It is not known whether this template adds metric scripts. ${runner.reason}`;

  // Warn before a reload or tab close drops unsaved layout changes.
  useEffect(() => {
    if (!dirty) return;
    const handler = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [dirty]);

  // Leave edit mode when the caller loses edit rights, e.g. after a role change.
  useEffect(() => {
    if (editing && dashboard && !mayEdit) setEditing(false);
  }, [dashboard, editing, mayEdit]);

  const storeResponse = (response: DashboardResponse) => {
    queryClient.setQueryData(getGetDashboardQueryKey(storedId), (current: unknown) =>
      current && typeof current === "object" ? { ...current, data: response } : current,
    );
    void queryClient.invalidateQueries({ queryKey: getGetDashboardQueryKey(storedId) });
    void queryClient.invalidateQueries({ queryKey: getListDashboardsQueryKey() });
  };

  const { shared, privateScripts, sharingBlocked, closeSharingBlocked, toggleSharing } =
    useDashboardSharing({
      canEdit,
      dashboard,
      savedPanels,
      storedId,
      updateMutation,
      storeResponse,
    });

  const update = (
    data: DashboardUpdateRequest,
    {
      success,
      failure,
      onDone,
    }: { success: string; failure: string; onDone?: (response: DashboardResponse) => void },
  ) => {
    updateMutation.mutate(
      { dashboardId: storedId, data },
      {
        onSuccess: (response) => {
          storeResponse(response.data);
          toast.success(success);
          onDone?.(response.data);
        },
        onError: (error) => toast.error(getApiErrorMessage(error, failure)),
      },
    );
  };

  const startEditing = () => {
    setDraft(savedPanels);
    setDraftVersion(dashboard?.version ?? null);
    setEditing(true);
  };

  const stopEditing = () => {
    if (dirty) {
      setPendingConfirm("leave-edit");
      return;
    }
    setEditing(false);
  };

  const savePanels = () => {
    const submitted = draft;
    update(
      {
        panels: submitted.map(toPanelModel),
        ...(draftVersion !== null ? { expected_version: draftVersion } : {}),
      },
      {
        success: "Dashboard saved",
        failure: "Failed to save the dashboard",
        // Adopt the server's copy so the draft matches what was stored, unless
        // the user kept editing while the request was in flight.
        onDone: (response) => {
          setDraftVersion(response.version);
          setDraft((current) => (current === submitted ? response.panels : current));
        },
      },
    );
  };

  /** Replace the draft with one the Agent proposed and the user applied; never saves. */
  const applyDraft = (code: string): boolean => {
    if (!mayEdit || (!isNew && !dashboard)) return false;
    const parsed = parseDashboardDraft(code, isNew, editing ? draft : savedPanels);
    if (!parsed.ok) {
      toast.error(parsed.problem);
      return false;
    }
    if (!editing) {
      setDraftVersion(dashboard?.version ?? null);
      setEditing(true);
    }
    setDraft(parsed.panels);
    if (parsed.meta) {
      setNewMeta(parsed.meta);
      if (parsed.meta.name.trim()) setNameMissing(false);
    }
    return true;
  };

  const editToolbarRef = useDashboardAgentBridge({
    isNew,
    dashboardId,
    dashboard,
    mayEdit,
    editing,
    draft,
    savedPanels,
    newMeta,
    draftVersion,
    chipId,
    dirty,
    applyDraft,
  });

  // Open the Agent panel on this page. Nothing is sent until the user asks.
  const openAgent = dock ? () => dock.openGeneralChat() : null;

  const createDashboard = () => {
    const name = newMeta.name.trim();
    if (!name) {
      setNameMissing(true);
      return;
    }
    createMutation.mutate(
      {
        data: {
          name,
          description: newMeta.description.trim(),
          // A new dashboard is private; sharing is an explicit action after it exists.
          visibility: "private",
          chip_id: chipId || null,
          panels: draft.map(toPanelModel),
          ...(draft.length === 0 && newMeta.template_id
            ? { template_id: newMeta.template_id }
            : {}),
        },
      },
      {
        onSuccess: (response) => {
          setCreated(true);
          void queryClient.invalidateQueries({ queryKey: getListDashboardsQueryKey() });
          toast.success("Dashboard created");
          void navigate({ href: `/dashboards/${response.data.dashboard_id}`, replace: true });
        },
        // The draft stays so the user can fix what QDash refused.
        onError: (error) =>
          toast.error(getApiErrorMessage(error, "Failed to create the dashboard")),
      },
    );
  };

  const handleDuplicate = () => {
    duplicateMutation.mutate(
      { dashboardId: storedId },
      {
        onSuccess: (response) => {
          void queryClient.invalidateQueries({ queryKey: getListDashboardsQueryKey() });
          toast.success(`Duplicated as "${response.data.name}"`);
          void navigate({ href: `/dashboards/${response.data.dashboard_id}` });
        },
        onError: (error) =>
          toast.error(getApiErrorMessage(error, "Failed to duplicate the dashboard")),
      },
    );
  };

  const handleDelete = () => {
    deleteMutation.mutate(
      { dashboardId: storedId },
      {
        onSuccess: () => {
          void queryClient.invalidateQueries({ queryKey: getListDashboardsQueryKey() });
          setPendingConfirm(null);
          toast.success("Dashboard deleted");
          void navigate({ href: "/dashboards" });
        },
        onError: (error) => {
          setPendingConfirm(null);
          toast.error(getApiErrorMessage(error, "Failed to delete the dashboard"));
        },
      },
    );
  };

  const handleSettings = (values: DashboardFormValues) => {
    setSettingsError(null);
    updateMutation.mutate(
      { dashboardId: storedId, data: values },
      {
        onSuccess: (response) => {
          storeResponse(response.data);
          // A settings save directly on top of the draft's base leaves its panels current.
          setDraftVersion((base) =>
            base !== null && response.data.version === base + 1 ? response.data.version : base,
          );
          setSettingsOpen(false);
          toast.success("Settings saved");
        },
        onError: (error) =>
          setSettingsError(getApiErrorMessage(error, "Failed to save the settings")),
      },
    );
  };

  // Stable, so memoized panel cards and the grid do not re-render on every page render.
  const handlePanelCommand = useCallback((panelId: string, command: PanelCommand) => {
    if (command === "edit") {
      setEditorPanelId(panelId);
      setEditorOpen(true);
      return;
    }
    setDraft((current) => applyPanelCommand(current, panelId, command));
  }, []);

  const handleLayoutCommit = useCallback((panelId: string, layout: PanelLayoutModel) => {
    setDraft((current) => applyLayoutCommit(current, panelId, layout));
  }, []);

  const renderPanel = useCallback(
    (panel: DashboardPanelResponse, dragEnabled: boolean) => (
      <DashboardPanelCard
        panel={panel}
        chipId={chipId}
        topologyId={topologyId}
        editing={editing}
        dragEnabled={dragEnabled}
        onCommand={handlePanelCommand}
      />
    ),
    [chipId, topologyId, editing, handlePanelCommand],
  );

  // A template preview is read-only: no menus, no dragging, starter scripts run as drafts.
  const renderPreviewPanel = useCallback(
    (panel: TemplatePreviewPanel) => (
      <DashboardPanelCard
        panel={panel}
        chipId={chipId}
        topologyId={topologyId}
        editing={false}
        onCommand={ignorePanelCommand}
        starterScript={
          panel.script_template_id ? starterScripts.get(panel.script_template_id) : undefined
        }
      />
    ),
    [chipId, topologyId, starterScripts],
  );

  const handleEditorSave = (panelDraft: PanelDraft) => {
    setDraft((current) => {
      if (editorPanelId) {
        return current.map((entry) =>
          entry.panel_id === editorPanelId ? { ...entry, ...panelDraft } : entry,
        );
      }
      return [
        ...current,
        {
          panel_id: newPanelId(),
          ...panelDraft,
          layout: nextPanelLayout(current, panelDraft.type),
        },
      ];
    });
    setEditorOpen(false);
  };

  if (isNew && !canEdit) {
    return <CannotCreateState />;
  }
  if (!isNew && dashboardQuery.isLoading) return <DashboardSkeleton />;
  if (!isNew && getApiErrorStatus(dashboardQuery.error) === 404) {
    return <NotFoundState />;
  }
  if (!isNew && (dashboardQuery.isError || !dashboard)) {
    return (
      <LoadFailedState
        error={dashboardQuery.error}
        onRetry={() => void dashboardQuery.refetch()}
        retrying={dashboardQuery.isRefetching}
      />
    );
  }

  const editorPanel = editorPanelId
    ? (draft.find((entry) => entry.panel_id === editorPanelId) ?? null)
    : null;
  const busy = updateMutation.isPending || createMutation.isPending;

  return (
    <PageContainer maxWidth>
      <DashboardHeader
        dashboard={dashboard}
        newMeta={newMeta}
        nameMissing={nameMissing}
        onNameChange={(name) => {
          setNewMeta((current) => ({ ...current, name }));
          if (name.trim()) setNameMissing(false);
        }}
        canEdit={canEdit}
        mayEdit={mayEdit}
        editing={editing}
        shared={shared}
        busy={busy}
        duplicatePending={duplicateMutation.isPending}
        openAgent={openAgent}
        onDuplicate={handleDuplicate}
        onStartEditing={startEditing}
        onToggleSharing={toggleSharing}
        onOpenSettings={() => {
          setSettingsError(null);
          setSettingsOpen(true);
        }}
        onRequestDelete={() => setPendingConfirm("delete")}
      />

      <div className="mb-4 flex items-center gap-3">
        <label htmlFor="dashboard-chip" className="text-xs text-base-content/60">
          Chip
        </label>
        <div className="w-full sm:w-72">
          <ChipSelector
            inputId="dashboard-chip"
            selectedChip={chipId}
            onChipSelect={(next) => {
              if (isNew) setNewMeta((current) => ({ ...current, chip_id: next || null }));
              else setChipParam(next && next !== dashboard?.chip_id ? next : null);
            }}
          />
        </div>
      </div>

      {editing && (
        <DashboardEditToolbar
          ref={editToolbarRef}
          isNew={isNew}
          dirty={dirty}
          busy={busy}
          saveBlocked={saveBlocked}
          panelCount={draft.length}
          onAddPanel={() => {
            setEditorPanelId(null);
            setEditorOpen(true);
          }}
          onDiscard={() => {
            setDraft(savedPanels);
            if (isNew) {
              setNewMeta(EMPTY_NEW_DASHBOARD);
              setNameMissing(false);
            }
          }}
          onSave={isNew ? createDashboard : savePanels}
          onDone={stopEditing}
        />
      )}

      {pendingTemplate ? (
        <DashboardTemplatePreview
          template={pendingTemplate}
          preview={templatePreview}
          panels={previewPanels}
          isLoading={templatePreviewQuery.isLoading}
          isError={templatePreviewQuery.isError}
          error={templatePreviewQuery.error}
          renderPanel={renderPreviewPanel}
        />
      ) : orderedPanels.length === 0 ? (
        <DashboardEmptyState
          isNew={isNew}
          mayEdit={mayEdit}
          openAgent={openAgent}
          onAddPanel={() => {
            if (!editing) startEditing();
            setEditorPanelId(null);
            setEditorOpen(true);
          }}
        />
      ) : (
        <DashboardGrid
          data-testid="dashboard-grid"
          panels={orderedPanels}
          editable={editing && mayEdit}
          renderPanel={renderPanel}
          onLayoutCommit={handleLayoutCommit}
        />
      )}

      {mayEdit && (
        <PanelEditorDialog
          open={editorOpen}
          panel={editorPanel}
          dashboardShared={shared}
          onOpenChange={setEditorOpen}
          onSave={handleEditorSave}
        />
      )}
      {mayEdit && dashboard && (
        <DashboardFormDialog
          open={settingsOpen}
          mode="edit"
          initial={{
            name: dashboard.name,
            description: dashboard.description,
            visibility: dashboard.visibility,
            chip_id: dashboard.chip_id,
          }}
          pending={busy}
          error={settingsError}
          onOpenChange={setSettingsOpen}
          onSubmit={handleSettings}
        />
      )}

      <ConfirmDialog
        open={pendingConfirm === "leave-edit"}
        title="Discard unsaved changes"
        description="Your panel changes have not been saved. Leave edit mode and discard them?"
        confirmLabel="Discard changes"
        destructive
        onOpenChange={(open) => !open && setPendingConfirm(null)}
        onConfirm={() => {
          setPendingConfirm(null);
          setDraft(savedPanels);
          setEditing(false);
        }}
      />
      <SharingBlockedDialog
        blocked={sharingBlocked}
        privateScripts={privateScripts}
        onClose={closeSharingBlocked}
      />
      <ConfirmDialog
        open={pendingConfirm === "delete"}
        title="Delete dashboard"
        description={`Delete "${dashboard?.name ?? ""}"? Project members it is shared with lose access too.`}
        confirmLabel="Delete"
        destructive
        pending={deleteMutation.isPending}
        onOpenChange={(open) => !open && setPendingConfirm(null)}
        onConfirm={handleDelete}
      />
    </PageContainer>
  );
}
