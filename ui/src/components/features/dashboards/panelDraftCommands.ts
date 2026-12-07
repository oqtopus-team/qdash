import type { DashboardPanelResponse, PanelLayoutModel } from "@/schemas";

import { MAX_PANELS } from "./dashboardDraft";
import type { PanelCommand } from "./DashboardPanelCard";
import {
  applyLayoutAction,
  clampLayout,
  nextPanelLayout,
  resolveCollisions,
  sameLayout,
} from "./layout";

export function newPanelId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `panel-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export function panelsEqual(
  a: readonly DashboardPanelResponse[],
  b: readonly DashboardPanelResponse[],
) {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** Apply a panel menu or keyboard command (other than "edit") to the draft. */
export function applyPanelCommand(
  current: DashboardPanelResponse[],
  panelId: string,
  command: Exclude<PanelCommand, "edit">,
): DashboardPanelResponse[] {
  const panel = current.find((entry) => entry.panel_id === panelId);
  if (!panel) return current;
  if (command === "remove") return current.filter((entry) => entry.panel_id !== panelId);
  if (command === "update-revision") {
    const latest = panel.latest_revision;
    if (panel.type !== "metric_script" || !latest) return current;
    return current.map((entry) =>
      entry.panel_id === panelId
        ? { ...entry, config: { ...entry.config, script_revision: latest } }
        : entry,
    );
  }
  if (command === "duplicate") {
    if (current.length >= MAX_PANELS) return current;
    const below = nextPanelLayout(current, panel.type);
    const copy: DashboardPanelResponse = {
      ...panel,
      panel_id: newPanelId(),
      title: panel.title ? `${panel.title} (copy)` : "",
      layout: { ...panel.layout, y: below.y },
      config: structuredClone(panel.config ?? {}),
    };
    return [...current, copy];
  }
  const moved = current.map((entry) =>
    entry.panel_id === panelId
      ? { ...entry, layout: applyLayoutAction(entry.layout, command) }
      : entry,
  );
  return resolveCollisions(moved, panelId);
}

/**
 * A drag or resize that ended on a new cell. It takes the same path as a menu or keyboard
 * step: clamp into the grid, then push the panels it covers down, so every edit leaves the
 * draft in one canonical shape that Save sends as is.
 */
export function applyLayoutCommit(
  current: DashboardPanelResponse[],
  panelId: string,
  layout: PanelLayoutModel,
): DashboardPanelResponse[] {
  const panel = current.find((entry) => entry.panel_id === panelId);
  const next = clampLayout(layout);
  if (!panel || sameLayout(panel.layout, next)) return current;
  const moved = current.map((entry) =>
    entry.panel_id === panelId ? { ...entry, layout: next } : entry,
  );
  return resolveCollisions(moved, panelId);
}
