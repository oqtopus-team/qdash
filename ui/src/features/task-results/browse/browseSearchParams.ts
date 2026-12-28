import type { SearchParamReader } from "@/features/task-results/taskResultsQuery";
import { readTaskResultFilters } from "@/features/task-results/taskResultsQuery";
import {
  DEFAULT_CRITERIA,
  type TaskResultsCriteria,
} from "@/features/task-results/browse/taskResultsFilter";
import { normalizeUtcInput } from "@/lib/utils/datetime";

/** The URL parameter of each filter; those both views share keep the Classic view's names. */
const PARAM_NAMES: Record<keyof TaskResultsCriteria, string> = {
  status: "status",
  chipId: "chip_id",
  taskName: "task_name",
  qid: "qid",
  executionId: "execution_id",
  username: "username",
  message: "message_contains",
  startFrom: "start_from",
  startTo: "start_to",
  includeText: "include",
  excludeText: "exclude",
  sortOrder: "sort",
};

const COMPACT_ONLY_FILTERS = ["startFrom", "startTo", "includeText", "excludeText"] as const;

function readTime(value: string | null): string {
  const time = value ? Date.parse(normalizeUtcInput(value)) : Number.NaN;
  return Number.isNaN(time) ? "" : new Date(time).toISOString();
}

/** The filters and sort order the URL holds; an invalid time bound counts as absent. */
export function readTaskResultsCriteria(searchParams: SearchParamReader): TaskResultsCriteria {
  return {
    ...readTaskResultFilters(searchParams),
    startFrom: readTime(searchParams.get(PARAM_NAMES.startFrom)),
    startTo: readTime(searchParams.get(PARAM_NAMES.startTo)),
    includeText: searchParams.get(PARAM_NAMES.includeText) ?? "",
    excludeText: searchParams.get(PARAM_NAMES.excludeText) ?? "",
    sortOrder: searchParams.get(PARAM_NAMES.sortOrder) === "oldest" ? "asc" : "desc",
  };
}

/** The current query string with `criteria` written into it; defaults are left out. */
export function writeTaskResultsCriteria(
  searchParams: SearchParamReader,
  criteria: TaskResultsCriteria,
): URLSearchParams {
  const next = new URLSearchParams(searchParams.toString());
  for (const key of Object.keys(PARAM_NAMES) as Array<keyof TaskResultsCriteria>) {
    const value = criteria[key].trim();
    if (!value || value === DEFAULT_CRITERIA[key]) next.delete(PARAM_NAMES[key]);
    else next.set(PARAM_NAMES[key], key === "sortOrder" ? "oldest" : value);
  }
  // The Classic view's page belongs to the filters it was opened with.
  next.delete("skip");
  return next;
}

/** Whether the URL holds filters that only the compact view applies. */
export function hasCompactOnlyFilters(searchParams: SearchParamReader): boolean {
  const criteria = readTaskResultsCriteria(searchParams);
  return COMPACT_ONLY_FILTERS.some((key) => criteria[key].trim() !== "");
}

/** One string per set of criteria, for comparing them and naming stored positions. */
export function criteriaKey(criteria: TaskResultsCriteria): string {
  return writeTaskResultsCriteria(new URLSearchParams(), criteria).toString();
}
