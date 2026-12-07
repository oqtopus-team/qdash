"use client";

import { useEffect, useRef, useState } from "react";

import type { DashboardPanelResponse, DashboardResponse } from "@/schemas";
import { useOptionalChatDock } from "@/contexts/ChatDockContext";

import {
  dashboardSuggestions,
  NEW_DASHBOARD_PATH,
  type NewDashboardMeta,
  serializeDashboardDraft,
} from "./dashboardDraft";

interface DashboardAgentState {
  isNew: boolean;
  dashboardId: string | null;
  dashboard: DashboardResponse | undefined;
  mayEdit: boolean;
  editing: boolean;
  draft: DashboardPanelResponse[];
  savedPanels: DashboardPanelResponse[];
  newMeta: NewDashboardMeta;
  draftVersion: number | null;
  chipId: string;
  dirty: boolean;
  applyDraft: (code: string) => boolean;
}

/**
 * Connect the page to the Agent panel. Returns the ref for the edit toolbar, which is
 * focused after the Agent sheet stepped aside for an applied draft.
 */
export function useDashboardAgentBridge(state: DashboardAgentState) {
  const dock = useOptionalChatDock();

  // After the Agent sheet stepped aside for an applied draft (narrow screens), show the edit
  // toolbar: its status says the draft is unsaved and its Save is the next step. The toolbar
  // renders with the draft, so focus waits for that commit.
  const editToolbarRef = useRef<HTMLDivElement>(null);
  const [revealRequest, setRevealRequest] = useState(0);
  useEffect(() => {
    if (revealRequest === 0) return;
    const toolbar = editToolbarRef.current;
    if (!toolbar) return;
    toolbar.scrollIntoView?.({ block: "nearest" });
    toolbar.focus({ preventScroll: true });
  }, [revealRequest]);

  // What the Agent panel reads when a turn is sent: the draft as JSON, for a dashboard the
  // user may save. Read-only viewers share only the route and title.
  const pageState = useRef(state);
  useEffect(() => {
    pageState.current = state;
    dock?.refreshPage();
  });
  const registerPage = dock?.registerPage;
  useEffect(() => {
    if (!registerPage) return;
    return registerPage({
      current: () => {
        const state = pageState.current;
        const name = state.isNew ? state.newMeta.name : (state.dashboard?.name ?? "");
        const path = state.isNew ? NEW_DASHBOARD_PATH : `/dashboards/${state.dashboardId}`;
        const title = state.isNew ? "New dashboard" : `Dashboard: ${name || state.dashboardId}`;
        const ready = state.mayEdit && (state.isNew || Boolean(state.dashboard));
        if (!ready) return { path, title };
        const panels = state.editing ? state.draft : state.savedPanels;
        return {
          path,
          title,
          dashboard: {
            ...(state.dashboard ? { dashboardId: state.dashboard.dashboard_id } : {}),
            name,
            description: state.isNew ? state.newMeta.description : state.dashboard?.description,
            visibility: state.dashboard?.visibility ?? "private",
            chipId: state.chipId ?? null,
            version: state.editing ? state.draftVersion : (state.dashboard?.version ?? null),
            code: serializeDashboardDraft(panels, state.isNew ? state.newMeta : null),
            dirty: state.dirty,
          },
        };
      },
      applyCode: (code) => pageState.current.applyDraft(code),
      revealAppliedCode: () => setRevealRequest((count) => count + 1),
      suggestions: () => {
        const state = pageState.current;
        if (!state.mayEdit) return [];
        const panels = state.editing ? state.draft : state.savedPanels;
        return dashboardSuggestions(state.isNew, panels.length === 0);
      },
    });
  }, [registerPage]);

  return editToolbarRef;
}
