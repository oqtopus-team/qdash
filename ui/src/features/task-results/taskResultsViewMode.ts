import type { SearchParamReader } from "@/features/task-results/taskResultsQuery";

export type TaskResultsViewMode = "classic" | "compact";

const VIEW_PARAM = "view";
const VIEW_STORAGE_KEY = "qdash_task_results_view_mode";

function parseViewMode(value: string | null): TaskResultsViewMode | null {
  return value === "classic" || value === "compact" ? value : null;
}

/** The view the URL names, or else the one this browser chose last; Classic without a choice. */
export function readTaskResultsViewMode(searchParams: SearchParamReader): TaskResultsViewMode {
  const fromUrl = parseViewMode(searchParams.get(VIEW_PARAM));
  if (fromUrl) return fromUrl;
  if (typeof window === "undefined") return "classic";
  try {
    return parseViewMode(window.localStorage.getItem(VIEW_STORAGE_KEY)) ?? "classic";
  } catch {
    // The browser denies storage.
    return "classic";
  }
}

/** Remember the view for links that name none, and return the query string that names it. */
export function selectTaskResultsViewMode(
  searchParams: SearchParamReader,
  mode: TaskResultsViewMode,
): string {
  try {
    window.localStorage.setItem(VIEW_STORAGE_KEY, mode);
  } catch {
    // Denied or full: the choice is not remembered, but the URL still names it.
  }
  const next = new URLSearchParams(searchParams.toString());
  next.set(VIEW_PARAM, mode);
  return next.toString();
}
