import { DEMO_ACCESS_TOKEN, IS_DEMO_MODE } from "@/lib/demo/demoMode";

const ACCESS_TOKEN_COOKIE = "access_token";
const PROJECT_STORAGE_KEY = "qdash_current_project_id";

function readCookie(name: string): string | null {
  if (typeof document === "undefined") {
    return null;
  }

  const cookie = document.cookie
    .split("; ")
    .find((row) => row.startsWith(`${name}=`))
    ?.split("=")[1];

  if (!cookie) {
    return null;
  }

  try {
    return decodeURIComponent(cookie);
  } catch {
    return null;
  }
}

/** The session's token; the static demo is always signed in. */
export function getAccessToken(): string | null {
  if (IS_DEMO_MODE) return DEMO_ACCESS_TOKEN;
  return readCookie(ACCESS_TOKEN_COOKIE);
}

/**
 * The project this tab works in, held in memory so that each tab keeps its own: `localStorage`
 * is shared by every tab, and a switch in one must not redirect another tab's requests.
 */
let activeProjectId: string | null = null;

/** The project the last tab chose, saved so that a new tab starts in it. */
export function getStoredProjectId(): string | null {
  if (typeof window === "undefined") {
    return null;
  }
  return localStorage.getItem(PROJECT_STORAGE_KEY);
}

/**
 * The project this tab's requests name in `X-Project-Id`: the tab's own selection, or, before
 * the tab has chosen one, the project saved by the last tab.
 */
export function getProjectId(): string | null {
  return activeProjectId ?? getStoredProjectId();
}

/**
 * Makes `projectId` this tab's project and saves it as the starting project of new tabs; `null`
 * forgets both, as on sign-out.
 */
export function setActiveProjectId(projectId: string | null): void {
  activeProjectId = projectId;
  if (typeof window === "undefined") {
    return;
  }
  if (projectId) {
    localStorage.setItem(PROJECT_STORAGE_KEY, projectId);
  } else {
    localStorage.removeItem(PROJECT_STORAGE_KEY);
  }
}

export function buildAuthHeaders(): Record<string, string> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };

  const accessToken = getAccessToken();
  if (accessToken) {
    headers.Authorization = `Bearer ${accessToken}`;
  }

  const projectId = getProjectId();
  if (projectId) {
    headers["X-Project-Id"] = projectId;
  }

  return headers;
}
