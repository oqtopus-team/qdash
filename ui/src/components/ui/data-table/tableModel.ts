import {
  columnFilteringFeature,
  columnVisibilityFeature,
  createFilteredRowModel,
  createPaginatedRowModel,
  createSortedRowModel,
  filterFn_includesString,
  globalFilteringFeature,
  rowPaginationFeature,
  rowSortingFeature,
  tableFeatures,
} from "@tanstack/react-table";
import type { ColumnVisibilityState, Row } from "@tanstack/react-table";

interface DataTableColumnMeta {
  className?: string;
}

export const dataTableFeatures = tableFeatures({
  columnFilteringFeature,
  columnVisibilityFeature,
  globalFilteringFeature,
  filteredRowModel: createFilteredRowModel(),
  filterFns: { includesString: filterFn_includesString },
  rowSortingFeature,
  sortedRowModel: createSortedRowModel(),
  rowPaginationFeature,
  paginatedRowModel: createPaginatedRowModel(),
  columnMeta: {} as DataTableColumnMeta,
});

export type DataTableRow<TData extends object> = Row<typeof dataTableFeatures, TData>;

/** Page size used for the "All" option; TanStack slices the whole row model into one page. */
export const ALL_ROWS_PAGE_SIZE = Number.MAX_SAFE_INTEGER;

const DEFAULT_PAGE_SIZE_OPTIONS = [25, 50, 100, 250];

/** Returns sorted, de-duplicated page sizes that always include the initial page size. */
export function normalizePageSizeOptions(
  options: readonly number[] | undefined,
  initialPageSize: number,
): number[] {
  const sizes = new Set(
    (options ?? DEFAULT_PAGE_SIZE_OPTIONS).filter(
      (size) => Number.isInteger(size) && size > 0 && size !== ALL_ROWS_PAGE_SIZE,
    ),
  );
  if (initialPageSize !== ALL_ROWS_PAGE_SIZE) sizes.add(initialPageSize);
  return [...sizes].sort((a, b) => a - b);
}

/** Maps a column's text alignment class to the matching flex justification for header content. */
export function headerJustifyClass(className: string | undefined): string {
  if (className?.includes("text-left")) return "justify-start";
  if (className?.includes("text-right")) return "justify-end";
  return "justify-center";
}

/**
 * Drops visibility entries for columns that no longer exist and, if every remaining column is
 * hidden, shows them all again so a column change can never leave the table without columns.
 */
export function reconcileColumnVisibility(
  visibility: ColumnVisibilityState,
  columnIds: readonly string[],
): ColumnVisibilityState {
  const reconciled: ColumnVisibilityState = {};
  for (const id of columnIds) {
    if (id in visibility) reconciled[id] = visibility[id];
  }
  const anyVisible = columnIds.some((id) => reconciled[id] !== false);
  return anyVisible ? reconciled : {};
}
