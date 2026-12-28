import type { ReactNode } from "react";
import {
  createContext,
  useCallback,
  useContext,
  useState,
  useEffect,
  useMemo,
  useRef,
} from "react";

import { useQueryClient } from "@tanstack/react-query";

import type { Query, QueryClient } from "@tanstack/react-query";
import { useLocation, useRouter } from "@tanstack/react-router";

import { useAuth } from "./AuthContext";

import type { ProjectResponse, ProjectRole } from "@/schemas";

import { useListProjects } from "@/client/projects/projects";
import {
  getAccessToken,
  getProjectId,
  getStoredProjectId,
  setActiveProjectId,
} from "@/lib/auth/session";
import { disposeAllBrowseCaches, disposeBrowseProjectsNotIn } from "@/lib/browse/invalidation";
import { isBrowseScopedQueryKey } from "@/lib/browse/scope";
import { currentSearch, urlWithSearch } from "@/lib/navigation";

interface ProjectContextType {
  currentProject: ProjectResponse | null;
  projects: ProjectResponse[];
  projectId: string | null;
  /**
   * The project views may browse now, or null while that is undecided. Before the provider has
   * chosen a project it is the saved one, so a page can start on it at once, but never while the
   * URL names another project, the user is known not to be a member, or the memberships of a new
   * session are still unknown.
   */
  browseProjectId: string | null;
  role: ProjectRole | null;
  isOwner: boolean;
  isEditor: boolean;
  isViewer: boolean;
  canEdit: boolean;
  can: (permission: ProjectPermission) => boolean;
  loading: boolean;
  /**
   * Makes a project current. A project missing from the loaded list, such as one just
   * created, is selected once the refetched list contains it.
   */
  switchProject: (projectId: string) => void;
  refreshProjects: () => void;
}

type ProjectPermission = "read" | "write" | "admin";

const ROLE_PERMISSIONS: Record<ProjectRole, ProjectPermission[]> = {
  owner: ["read", "write", "admin"],
  editor: ["read", "write"],
  viewer: ["read"],
};

const ProjectContext = createContext<ProjectContextType | undefined>(undefined);

/** Project lists and memberships change rarely; do not refetch them on every mount. */
const PROJECT_QUERY_STALE_TIME_MS = 5 * 60_000;

/**
 * Query parameters that name a record of one project: a chip, a cooldown, or an execution and
 * its target. An explicit project switch removes them, so the next project's pages start from
 * their own defaults instead of asking the API for the previous project's records. Filters that
 * mean the same thing in every project (dates, views, task names) are kept.
 */
const PROJECT_SCOPED_QUERY_PARAMS = [
  "chip",
  "chip_id",
  "cooldown",
  "execution",
  "executionChip",
  "executionTarget",
  "sourceTaskId",
] as const;

/** Queries whose answer does not depend on the `X-Project-Id` header. */
function isProjectIndependentQuery(query: Query): boolean {
  const head = query.queryKey[0];
  return typeof head === "string" && (head.startsWith("/projects") || head.startsWith("/auth"));
}

/**
 * Drops the cached answers of the previous project and refetches the queries on screen.
 *
 * Requests carry the tab's project, and generated query keys do not include it, so data
 * cached for one project would otherwise show under the same key in the next one (a chip ID can
 * exist in both). Resetting, unlike invalidating, also clears the data shown while the refetch
 * runs and cancels requests still in flight, so a late answer for the previous project is never
 * written to the cache.
 *
 * Browse-scoped queries name their project in both the key and the request, so they are kept and
 * shown again at once when the user returns to the project.
 */
function resetProjectScopedQueries(queryClient: QueryClient) {
  void queryClient.resetQueries({
    predicate: (query) =>
      !isProjectIndependentQuery(query) && !isBrowseScopedQueryKey(query.queryKey),
  });
}

/** The project a query string names, or null. */
function projectParam(search: string): string | null {
  return new URLSearchParams(search).get("project");
}

export function ProjectProvider({ children }: { children: ReactNode }) {
  const { user, accessToken, loading: authLoading, userLoading } = useAuth();
  const queryClient = useQueryClient();
  const { history } = useRouter();
  const pathname = useLocation({ select: (location) => location.pathname });
  const searchStr = useLocation({ select: (location) => location.searchStr });
  const [urlProjectId, setUrlProjectId] = useState<string | null>(null);
  const [urlProjectInitialized, setUrlProjectInitialized] = useState(false);
  // A navigation that names a project counts from this very render, before the page it opens can
  // ask for anything. Later writes of the provider itself reach the router's location with a
  // delay, so a location the history has already moved on from is ignored.
  const [seenSearchStr, setSeenSearchStr] = useState(searchStr);
  if (searchStr !== seenSearchStr) {
    setSeenSearchStr(searchStr);
    const named = projectParam(searchStr);
    if (named && named === projectParam(history.location.search)) setUrlProjectId(named);
  }
  const [currentProject, setCurrentProject] = useState<ProjectResponse | null>(null);
  const [projectId, setProjectId] = useState<string | null>(null);
  const [pendingProjectId, setPendingProjectId] = useState<string | null>(null);

  const {
    data: projectsData,
    isLoading,
    refetch,
  } = useListProjects({
    query: {
      enabled: !!accessToken,
      retry: false,
      staleTime: PROJECT_QUERY_STALE_TIME_MS,
    },
  });

  const projects = useMemo(
    () => projectsData?.data?.projects ?? [],
    [projectsData?.data?.projects],
  );

  // Set from a change of session until its memberships are known. Until then neither the
  // previous session's list nor the saved project says what may be shown.
  const [membershipsPending, setMembershipsPending] = useState(false);

  // What was browsed in a project the user cannot open goes as soon as the memberships are known.
  useEffect(() => {
    if (!projectsData) return;
    const memberships = new Set(projects.map((project) => project.project_id));
    disposeBrowseProjectsNotIn(queryClient, memberships);
    setMembershipsPending(false);
  }, [projects, projectsData, queryClient]);

  const username = user?.username;
  const browsingUser = useRef<string | undefined>(undefined);

  // The token the cached answers were asked with. The cookie is shared by every tab and reports
  // no change, so another tab may have signed out, or signed someone else in, meanwhile.
  const sessionToken = useRef<string | null>(null);
  const followSession = useCallback(() => {
    const token = getAccessToken();
    const previous = sessionToken.current;
    if (token === previous) return;
    sessionToken.current = token;
    if (previous === null) return;

    disposeAllBrowseCaches(queryClient);
    browsingUser.current = undefined;
    setMembershipsPending(true);
    setCurrentProject(null);
    setProjectId(null);
    if (token) {
      // Everything else was answered for the previous session too, the user and the project list
      // first of all; what is on screen is asked for again.
      void queryClient.resetQueries();
    } else {
      // Nothing can be asked for without a session.
      for (const query of queryClient.getQueryCache().getAll()) query.reset();
    }
  }, [queryClient]);
  useEffect(() => {
    followSession();
    window.addEventListener("focus", followSession);
    document.addEventListener("visibilitychange", followSession);
    return () => {
      window.removeEventListener("focus", followSession);
      document.removeEventListener("visibilitychange", followSession);
    };
    // `accessToken` changes when this tab itself signs in or out.
  }, [accessToken, followSession]);

  // The server may also name another user for the same token.
  useEffect(() => {
    if (!username) return;
    if (browsingUser.current && browsingUser.current !== username) {
      disposeAllBrowseCaches(queryClient);
    }
    browsingUser.current = username;
  }, [queryClient, username]);

  const writeProjectToUrl = useCallback(
    (
      nextProjectId: string,
      mode: "push" | "replace" = "replace",
      options: { clearProjectScopedParams?: boolean } = {},
    ) => {
      try {
        // The router writes a navigation to the URL a moment later. Without the flush, a page that
        // has just put its default chip in the URL would lose it to the older URL read here.
        history.flush();
        const params = new URLSearchParams(currentSearch());
        params.set("project", nextProjectId);
        if (options.clearProjectScopedParams) {
          for (const key of PROJECT_SCOPED_QUERY_PARAMS) params.delete(key);
        }
        const nextUrl = urlWithSearch(params);
        if (mode === "push") {
          window.history.pushState(null, "", nextUrl);
        } else {
          window.history.replaceState(null, "", nextUrl);
        }
        setUrlProjectId(nextProjectId);
      } catch (error) {
        console.warn("Failed to update project URL state:", error);
      }
    },
    [history],
  );

  const clearProjectFromUrl = useCallback(() => {
    try {
      history.flush();
      const params = new URLSearchParams(currentSearch());
      params.delete("project");
      window.history.replaceState(null, "", urlWithSearch(params));
      setUrlProjectId(null);
    } catch (error) {
      console.warn("Failed to clear project URL state:", error);
    }
  }, [history]);

  const readProjectFromUrl = useCallback(() => {
    setUrlProjectId(projectParam(currentSearch()));
    setUrlProjectInitialized(true);
  }, []);

  useEffect(() => {
    readProjectFromUrl();
    window.addEventListener("popstate", readProjectFromUrl);
    return () => window.removeEventListener("popstate", readProjectFromUrl);
  }, [readProjectFromUrl]);

  // A navigation to another page, or one that rewrites the query string such as a link to
  // `/settings?tab=project`, can drop `project`. Put the tab's project back, so a reload or a
  // copied link stays in it; a URL naming another project is left to the selection.
  useEffect(() => {
    if (!projectId) return;
    history.flush();
    const namedProjectId = projectParam(currentSearch());
    if (namedProjectId) setUrlProjectId(namedProjectId);
    else writeProjectToUrl(projectId);
  }, [history, pathname, searchStr, projectId, writeProjectToUrl]);

  useEffect(() => {
    if (!urlProjectInitialized || membershipsPending || !projects.length) return;

    const listed = (id: string | null | undefined) =>
      id ? (projects.find((p) => p.project_id === id) ?? null) : null;
    // The URL decides first, then the tab's own project; the project another tab saved only
    // seeds a tab that has none yet.
    const chosenProject = listed(urlProjectId) ?? listed(projectId) ?? listed(getStoredProjectId());
    // Without a choice, the user's default decides. Wait while the signed-in user is loading
    // instead of taking the first project, which would then replace the default for good; once
    // `/auth/me` has failed, fall back to the first project rather than wait forever.
    if (!chosenProject && (authLoading || userLoading)) return;
    const nextProject = chosenProject ?? listed(user?.default_project_id) ?? projects[0] ?? null;

    if (!nextProject) return;

    if (nextProject.project_id !== projectId) {
      // Requests so far carried the saved project. When the URL (a deep link, or Back to an
      // entry of another project) names a different one, their answers belong to that project.
      const requestedProjectId = getProjectId();
      setCurrentProject(nextProject);
      setProjectId(nextProject.project_id);
      setActiveProjectId(nextProject.project_id);

      if (projectId !== null || requestedProjectId !== nextProject.project_id) {
        resetProjectScopedQueries(queryClient);
      }
    }

    if (urlProjectId !== nextProject.project_id) {
      writeProjectToUrl(nextProject.project_id);
    }
  }, [
    projectId,
    authLoading,
    membershipsPending,
    projects,
    queryClient,
    urlProjectId,
    urlProjectInitialized,
    user,
    userLoading,
    writeProjectToUrl,
  ]);

  useEffect(() => {
    // Until the provider has read the cookie, a missing token does not mean signed out.
    // Clearing the stored project here would make the first project choice reset every query.
    if (authLoading) return;

    if (!accessToken) {
      disposeAllBrowseCaches(queryClient);
      browsingUser.current = undefined;
      setCurrentProject(null);
      setProjectId(null);
      setActiveProjectId(null);
      return;
    }

    if (!urlProjectInitialized || isLoading || projects.length > 0) return;

    setCurrentProject(null);
    setProjectId(null);
    setActiveProjectId(null);
    clearProjectFromUrl();
  }, [
    accessToken,
    authLoading,
    clearProjectFromUrl,
    isLoading,
    projects.length,
    queryClient,
    urlProjectInitialized,
  ]);

  const selectProject = useCallback(
    (project: ProjectResponse) => {
      if (project.project_id === projectId) return;
      setCurrentProject(project);
      setProjectId(project.project_id);
      setActiveProjectId(project.project_id);
      // A new history entry, so Back returns to the previous project with its chip intact.
      writeProjectToUrl(project.project_id, "push", { clearProjectScopedParams: true });
      resetProjectScopedQueries(queryClient);
    },
    [projectId, queryClient, writeProjectToUrl],
  );

  const switchProject = useCallback(
    (newProjectId: string) => {
      const project = projects.find((p) => p.project_id === newProjectId);
      if (project) {
        // A later choice supersedes a project still waiting for the refetched list.
        setPendingProjectId(null);
        selectProject(project);
        return;
      }
      // Not loaded yet: keep the current project until the refetched list has the new one,
      // so the selection effect never falls back to another project in between.
      setPendingProjectId(newProjectId);
      void refetch().then((result) => {
        const loaded = result.data?.data?.projects ?? [];
        if (!loaded.some((p) => p.project_id === newProjectId)) setPendingProjectId(null);
      });
    },
    [projects, refetch, selectProject],
  );

  useEffect(() => {
    if (!pendingProjectId) return;
    const project = projects.find((p) => p.project_id === pendingProjectId);
    if (!project) return;
    setPendingProjectId(null);
    selectProject(project);
  }, [pendingProjectId, projects, selectProject]);

  const refreshProjects = useCallback(() => {
    refetch();
  }, [refetch]);

  // The list is refetched after a rename, so prefer its copy over the one kept at selection.
  const activeProject = useMemo(
    () => projects.find((p) => p.project_id === projectId) ?? currentProject,
    [currentProject, projectId, projects],
  );

  // The list answers with the user's role in each project, so the role follows the project.
  const role: ProjectRole | null = activeProject?.role ?? null;
  const isOwner = role === "owner";
  const isEditor = role === "editor";
  const isViewer = role === "viewer";
  const can = useCallback(
    (permission: ProjectPermission) => (role ? ROLE_PERMISSIONS[role].includes(permission) : false),
    [role],
  );
  const canEdit = can("write");

  // While the first project waits for `/auth/me`, the tab has projects but none chosen yet;
  // reporting that as loaded would flash the no-project state until the user arrives.
  const awaitingSelection =
    projectId === null && projects.length > 0 && (authLoading || userLoading);
  const loading = isLoading || awaitingSelection;

  const linkedProjectId = urlProjectInitialized ? urlProjectId : projectParam(currentSearch());
  const candidateId = projectId ?? getProjectId();
  const isKnownNonMember =
    projectsData !== undefined && !projects.some((p) => p.project_id === candidateId);
  const browseProjectId =
    membershipsPending || isKnownNonMember || (linkedProjectId && linkedProjectId !== candidateId)
      ? null
      : candidateId;

  const value = useMemo<ProjectContextType>(
    () => ({
      currentProject: activeProject,
      projects,
      projectId,
      browseProjectId,
      role,
      isOwner,
      isEditor,
      isViewer,
      canEdit,
      can,
      loading,
      switchProject,
      refreshProjects,
    }),
    [
      activeProject,
      projects,
      projectId,
      browseProjectId,
      role,
      isOwner,
      isEditor,
      isViewer,
      canEdit,
      can,
      loading,
      switchProject,
      refreshProjects,
    ],
  );

  return <ProjectContext.Provider value={value}>{children}</ProjectContext.Provider>;
}

/** The project context, or null outside a `ProjectProvider`. */
export function useProjectOptional(): ProjectContextType | null {
  return useContext(ProjectContext) ?? null;
}

export function useProject() {
  const context = useContext(ProjectContext);
  if (context === undefined) {
    throw new Error("useProject must be used within a ProjectProvider");
  }
  return context;
}
