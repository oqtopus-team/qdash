import { useCallback, useLayoutEffect, useMemo, useSyncExternalStore } from "react";

import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";
import { figurePreviewCache } from "@/features/task-results/browse/figureLoader";
import {
  type FigureSnapshot,
  figureVersion,
  type FigureRequest,
  resultScopeKey,
} from "@/features/task-results/browse/figurePreviewCache";
import { getAccessToken, getProjectId } from "@/lib/auth/session";
import type { TaskResultListItem } from "@/schemas";

export interface ResultScope {
  key: string;
  projectId: string | null;
}

/** The session cookie reports no change; another tab may have replaced it while this one was away. */
function subscribeToSession(onChange: () => void): () => void {
  window.addEventListener("focus", onChange);
  document.addEventListener("visibilitychange", onChange);
  return () => {
    window.removeEventListener("focus", onChange);
    document.removeEventListener("visibilitychange", onChange);
  };
}

/** The scope the results on screen belong to: the current project and session. */
export function useResultScope(): ResultScope {
  const { projectId: selectedProjectId } = useProject();
  // Renders again on sign-in and sign-out, which reads the cookie that requests send.
  useAuth();
  const accessToken = useSyncExternalStore(subscribeToSession, getAccessToken);
  const projectId = selectedProjectId ?? getProjectId();
  const key = resultScopeKey(projectId, accessToken);
  return useMemo(() => ({ key, projectId }), [key, projectId]);
}

/**
 * Binds the figure cache to the scope on screen as soon as the project or the session changes.
 * It runs in a layout effect, so the previous scope's requests and URLs are gone before the
 * figures of the new one subscribe.
 */
export function useFigureCacheScope({ key, projectId }: ResultScope): void {
  useLayoutEffect(() => {
    figurePreviewCache.setScope(key, projectId);
  }, [key, projectId]);
}

interface FigurePreviewUrlOptions extends Pick<FigureRequest, "figureIndex" | "variant"> {
  scopeKey: string;
  item: TaskResultListItem;
  /** Load the figure while mounted; otherwise only read what the cache already holds. */
  enabled?: boolean;
}

/**
 * The state of one figure image. The answer is read by the figure's own key on every render, so
 * a late response for another figure, or for an earlier state of the result, never shows here.
 */
export function useFigurePreviewUrl({
  scopeKey,
  item,
  figureIndex,
  variant,
  enabled = true,
}: FigurePreviewUrlOptions): FigureSnapshot {
  const taskId = item.task_id;
  const version = figureVersion(item);
  const request = useMemo(
    () => ({ taskId, version, figureIndex, variant }),
    [taskId, version, figureIndex, variant],
  );
  const subscribe = useCallback(
    (onChange: () => void) =>
      enabled ? figurePreviewCache.subscribe(scopeKey, request, onChange) : () => undefined,
    [enabled, scopeKey, request],
  );
  return useSyncExternalStore(subscribe, () => figurePreviewCache.getSnapshot(scopeKey, request));
}
