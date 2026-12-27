import { normalizeUtcInput } from "@/lib/utils/datetime";
import type { TaskResultListItem } from "@/schemas";

/** What the compact view filters and sorts by; an empty string leaves a filter out. */
export interface TaskResultsCriteria {
  /** A task status, or "all". */
  status: string;
  chipId: string;
  taskName: string;
  /** The whole target, as the API matches it; `includeText` finds part of one. */
  qid: string;
  /** The whole execution ID, as the API matches it. */
  executionId: string;
  username: string;
  message: string;
  /** Inclusive ISO bounds of the start time. */
  startFrom: string;
  startTo: string;
  /**
   * Space-separated tokens that must all appear in the task name, target, chip, message, or the
   * task or execution ID.
   */
  includeText: string;
  /** Space-separated tokens of which none may appear in those fields. */
  excludeText: string;
  sortOrder: "desc" | "asc";
}

export const DEFAULT_CRITERIA: TaskResultsCriteria = {
  status: "all",
  chipId: "",
  taskName: "",
  qid: "",
  executionId: "",
  username: "",
  message: "",
  startFrom: "",
  startTo: "",
  includeText: "",
  excludeText: "",
  sortOrder: "desc",
};

/** A row with the lowercased text and parsed time every filter pass reads. */
interface PreparedRow {
  item: TaskResultListItem;
  startMs: number;
  message: string;
  searchText: string;
}

/** Epoch milliseconds, with a zoneless time read as UTC; NaN without one. */
export function parseTime(value: string | null | undefined): number {
  return value ? Date.parse(normalizeUtcInput(value)) : Number.NaN;
}

/** The API's order: newest start first, `task_id` breaking ties in ascending order, results without a start last. */
function compareNewestFirst(a: PreparedRow, b: PreparedRow): number {
  const aMissing = Number.isNaN(a.startMs);
  const bMissing = Number.isNaN(b.startMs);
  if (aMissing !== bMissing) return aMissing ? 1 : -1;
  if (!aMissing && a.startMs !== b.startMs) return b.startMs - a.startMs;
  if (a.item.task_id === b.item.task_id) return 0;
  return a.item.task_id < b.item.task_id ? -1 : 1;
}

function prepareRow(item: TaskResultListItem): PreparedRow {
  return {
    item,
    startMs: parseTime(item.start_at),
    message: (item.message ?? "").toLowerCase(),
    // On lines of their own, so no token matches across two fields.
    searchText: [
      item.task_name,
      item.qid,
      item.execution_id,
      item.chip_id,
      item.task_id,
      item.message,
    ]
      .join("\n")
      .toLowerCase(),
  };
}

// Keyed by the array, so each keystroke over the same index reuses its sorted, lowercased rows,
// and a replaced index frees them.
const preparedByItems = new WeakMap<readonly TaskResultListItem[], PreparedRow[]>();

function preparedRows(items: readonly TaskResultListItem[]): PreparedRow[] {
  const known = preparedByItems.get(items);
  if (known) return known;
  const rows = items.map(prepareRow).sort(compareNewestFirst);
  preparedByItems.set(items, rows);
  return rows;
}

function tokens(text: string): string[] {
  return text.toLowerCase().split(/\s+/).filter(Boolean);
}

function rowMatcher(criteria: TaskResultsCriteria): (row: PreparedRow) => boolean {
  const chipId = criteria.chipId.trim();
  const taskName = criteria.taskName.trim();
  const username = criteria.username.trim();
  const qid = criteria.qid.trim();
  const executionId = criteria.executionId.trim();
  const message = criteria.message.trim().toLowerCase();
  const fromMs = parseTime(criteria.startFrom);
  const toMs = parseTime(criteria.startTo);
  const hasFrom = !Number.isNaN(fromMs);
  const hasTo = !Number.isNaN(toMs);
  const included = tokens(criteria.includeText);
  const excluded = tokens(criteria.excludeText);

  return (row) => {
    if (chipId && row.item.chip_id !== chipId) return false;
    if (taskName && row.item.task_name !== taskName) return false;
    if (username && row.item.username !== username) return false;
    if (qid && row.item.qid !== qid) return false;
    if (executionId && row.item.execution_id !== executionId) return false;
    // Negated comparisons, so a row without a start time (NaN) fails a time bound.
    if (hasFrom && !(row.startMs >= fromMs)) return false;
    if (hasTo && !(row.startMs <= toMs)) return false;
    if (message && !row.message.includes(message)) return false;
    for (const token of included) if (!row.searchText.includes(token)) return false;
    for (const token of excluded) if (row.searchText.includes(token)) return false;
    return true;
  };
}

function inSortOrder(newestFirst: PreparedRow[], sortOrder: "desc" | "asc"): TaskResultListItem[] {
  const items = newestFirst.map((row) => row.item);
  // The exact reverse, as in the API: `task_id` breaks ties in descending order, and results
  // without a start time come first, where MongoDB sorts a missing value.
  return sortOrder === "asc" ? items.reverse() : items;
}

export interface FilteredTaskResults {
  items: TaskResultListItem[];
  /** Results by status that match every filter except the status, as the API counts them. */
  statusCounts: Record<string, number>;
}

/** The matching results in order, with the counts the status tabs show, in one pass. */
export function filterTaskResultsWithCounts(
  items: readonly TaskResultListItem[],
  criteria: TaskResultsCriteria,
): FilteredTaskResults {
  const matches = rowMatcher(criteria);
  const statusCounts: Record<string, number> = {};
  const rows: PreparedRow[] = [];
  for (const row of preparedRows(items)) {
    if (!matches(row)) continue;
    const { status } = row.item;
    statusCounts[status] = (statusCounts[status] ?? 0) + 1;
    if (criteria.status === "all" || status === criteria.status) rows.push(row);
  }
  return { items: inSortOrder(rows, criteria.sortOrder), statusCounts };
}

/** The results that match every criterion, ordered by start time with `task_id` breaking ties. */
export function filterAndSortTaskResults(
  items: readonly TaskResultListItem[],
  criteria: TaskResultsCriteria,
): TaskResultListItem[] {
  return filterTaskResultsWithCounts(items, criteria).items;
}
