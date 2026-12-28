import type { AxiosRequestConfig } from "axios";

/**
 * Head of every query key of the project-scoped browsing layer.
 *
 * Generated keys leave the project out, as requests name it in the `X-Project-Id` header. A key
 * of this layer is `["browse", projectId, ...generatedKey]` and its request is pinned to that
 * project, so an entry is only ever filled with its own project's data and stays valid when the
 * tab switches project.
 */
const BROWSE_QUERY_PREFIX = "browse" as const;

export function scopedQueryKey<T extends readonly unknown[]>(projectId: string, baseKey: T) {
  return [BROWSE_QUERY_PREFIX, projectId, ...baseKey] as const;
}

/** The project a browse-scoped key belongs to; null for any other key. */
export function projectIdFromBrowseKey(queryKey: readonly unknown[]): string | null {
  const [prefix, projectId] = queryKey;
  return prefix === BROWSE_QUERY_PREFIX && typeof projectId === "string" ? projectId : null;
}

export function isBrowseScopedQueryKey(queryKey: readonly unknown[]): boolean {
  return projectIdFromBrowseKey(queryKey) !== null;
}

/**
 * Request options that name `projectId` from the start. Without them the header is read when the
 * request is sent, so a project switch in between would redirect it to the other project.
 */
export function pinnedProjectRequest(
  projectId: string,
  options?: AxiosRequestConfig,
): AxiosRequestConfig {
  return { ...options, headers: { ...options?.headers, "X-Project-Id": projectId } };
}
