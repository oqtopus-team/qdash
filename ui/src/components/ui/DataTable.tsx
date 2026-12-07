import { FlexRender, functionalUpdate, useTable } from "@tanstack/react-table";
import type { ColumnDef, ColumnVisibilityState } from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import type { ReactNode } from "react";
import { useCallback, useMemo, useRef, useState } from "react";

import { DataTableBody, VirtualizedDataTableBody } from "./data-table/DataTableBody";
import { DataTableColumnToggle } from "./data-table/DataTableColumnToggle";
import { DataTablePagination } from "./data-table/DataTablePagination";
import { DataTableSearch } from "./data-table/DataTableSearch";
import {
  ALL_ROWS_PAGE_SIZE,
  dataTableFeatures,
  headerJustifyClass,
  normalizePageSizeOptions,
  reconcileColumnVisibility,
} from "./data-table/tableModel";
import { EmptyState } from "./EmptyState";

interface DataTableColumn<TData extends object> {
  key: string;
  label: string;
  sortable?: boolean;
  className?: string;
  /** Whether the column can be hidden from the Columns menu. Defaults to `true`. */
  hideable?: boolean;
  // Cell values vary by dynamic analysis columns; row data remains strongly typed.
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  render?: (value: any, row: TData) => ReactNode;
}

interface DataTableProps<TData extends object> {
  title: string;
  data: TData[];
  columns: DataTableColumn<TData>[];
  searchable?: boolean;
  searchPlaceholder?: string;
  /** Restricts search to one column. Takes precedence over `searchKeys`. */
  searchKey?: string;
  /** Columns to search. When neither `searchKey` nor `searchKeys` is set, all columns are searched. */
  searchKeys?: string[];
  /** Initial page size. */
  pageSize?: number;
  /** Page sizes offered in the selector; the initial `pageSize` is always included. */
  pageSizeOptions?: number[];
  /** Offer an "All" page size. Defaults to `true`. */
  showAllPageSizeOption?: boolean;
  /** Show the Columns visibility menu when there are at least two columns. Defaults to `true`. */
  columnVisibilityToggle?: boolean;
  /**
   * Render only the rows near the viewport. `"auto"` virtualizes when the current page has more
   * than `virtualizeThreshold` rows, such as with the "All" page size.
   */
  virtualize?: boolean | "auto";
  virtualizeThreshold?: number;
  actions?: ReactNode;
  className?: string;
  emptyMessage?: string;
}

function getCellValue<TData extends object>(row: TData, key: string): unknown {
  return Reflect.get(row, key);
}

function SortIcon({ direction }: { direction: false | "asc" | "desc" }) {
  const className = "h-3.5 w-3.5 shrink-0";
  if (direction === "asc") return <ArrowUp className={className} aria-hidden="true" />;
  if (direction === "desc") return <ArrowDown className={className} aria-hidden="true" />;
  return <ArrowUpDown className={`${className} opacity-40`} aria-hidden="true" />;
}

/**
 * Reusable data table backed by TanStack Table for sorting, filtering, column visibility,
 * pagination, and optional row virtualization.
 */
export function DataTable<TData extends object>({
  title,
  data,
  columns,
  searchable = false,
  searchPlaceholder = "Search...",
  searchKey,
  searchKeys,
  pageSize = 50,
  pageSizeOptions,
  showAllPageSizeOption = true,
  columnVisibilityToggle = true,
  virtualize = "auto",
  virtualizeThreshold = 100,
  actions,
  className = "",
  emptyMessage = "No data available",
}: DataTableProps<TData>) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const getScrollElement = useCallback(() => scrollRef.current, []);

  const searchColumnIds = useMemo(() => {
    if (searchKey) return new Set([searchKey]);
    if (searchKeys && searchKeys.length > 0) return new Set(searchKeys);
    return new Set(columns.map((column) => column.key));
  }, [columns, searchKey, searchKeys]);

  const [storedColumnVisibility, setStoredColumnVisibility] = useState<ColumnVisibilityState>({});
  const columnIds = useMemo(() => columns.map((column) => column.key), [columns]);
  const columnVisibility = reconcileColumnVisibility(storedColumnVisibility, columnIds);

  const tableColumns = useMemo<ColumnDef<typeof dataTableFeatures, TData, unknown>[]>(
    () =>
      columns.map((column) => ({
        id: column.key,
        accessorFn: (row: TData) => getCellValue(row, column.key),
        header: column.label,
        enableSorting: column.sortable ?? false,
        enableHiding: column.hideable ?? true,
        enableGlobalFilter: searchColumnIds.has(column.key),
        meta: { className: column.className },
        cell: ({ getValue, row }) => {
          const value = getValue();
          return column.render ? column.render(value, row.original) : String(value ?? "");
        },
      })),
    [columns, searchColumnIds],
  );

  const table = useTable({
    features: dataTableFeatures,
    data,
    columns: tableColumns,
    initialState: { pagination: { pageIndex: 0, pageSize } },
    state: { columnVisibility },
    onColumnVisibilityChange: (updater) =>
      setStoredColumnVisibility((previous) =>
        functionalUpdate(updater, reconcileColumnVisibility(previous, columnIds)),
      ),
    globalFilterFn: "includesString",
    getColumnCanGlobalFilter: (column) => searchColumnIds.has(column.id),
    enableMultiSort: false,
    enableSortingRemoval: false,
    sortDescFirst: true,
  });

  const filter = String(table.state.globalFilter ?? "");
  const processedRows = table.getPrePaginatedRowModel().rows;
  const visibleRows = table.getRowModel().rows;
  const { pageIndex, pageSize: currentPageSize } = table.state.pagination;
  const leafColumns = table.getAllLeafColumns();
  const visibleColumnCount = table.getVisibleLeafColumns().length;
  const sizeOptions = normalizePageSizeOptions(pageSizeOptions, pageSize);
  // Page-size choices only matter once the rows can exceed the smallest page.
  const showPageSizeSelector =
    processedRows.length > Math.min(sizeOptions[0] ?? pageSize, currentPageSize);
  const showAllOption = showAllPageSizeOption && data.length > (sizeOptions[0] ?? pageSize);
  const shouldVirtualize =
    virtualize === true || (virtualize === "auto" && visibleRows.length > virtualizeThreshold);

  const handleFilterChange = (value: string) => {
    table.setGlobalFilter(value);
    table.setPageIndex(0);
  };

  return (
    <div className={`card bg-base-100 shadow-sm p-4 sm:p-8 border border-base-300 ${className}`}>
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-3 mb-4 sm:mb-6">
        <div className="flex flex-wrap items-center gap-2 sm:gap-4">
          <h2 className="text-sm font-medium">{title}</h2>
          {actions}
        </div>

        <div className="flex items-center gap-2 sm:gap-4 w-full sm:w-auto">
          {searchable && (
            <div className="flex-1 sm:flex-none">
              <DataTableSearch
                value={filter}
                onChange={handleFilterChange}
                placeholder={searchPlaceholder}
                label={`Search ${title}`}
              />
            </div>
          )}
          {columnVisibilityToggle && leafColumns.length > 1 && (
            <DataTableColumnToggle
              columns={leafColumns.map((column) => ({
                id: column.id,
                label: String(column.columnDef.header ?? column.id),
                visible: column.getIsVisible(),
                canHide: column.getCanHide(),
              }))}
              onToggle={(columnId, visible) => table.getColumn(columnId)?.toggleVisibility(visible)}
            />
          )}
          <p role="status" className="text-sm text-base-content/70 whitespace-nowrap">
            {filter
              ? `Filtered: ${processedRows.length} of ${data.length}`
              : `${data.length} total`}
          </p>
        </div>
      </div>

      <div
        ref={scrollRef}
        data-virtualized={shouldVirtualize || undefined}
        className={`-mx-4 sm:mx-0 min-h-[300px] ${
          shouldVirtualize ? "max-h-[70vh] overflow-auto" : "overflow-x-auto"
        }`}
      >
        {processedRows.length === 0 ? (
          <EmptyState
            title={filter ? "No results found" : emptyMessage}
            description={filter ? "Try adjusting your search criteria." : undefined}
            emoji={filter ? "magnifying-glass" : "empty"}
            size="sm"
          />
        ) : (
          <table
            aria-label={title}
            aria-rowcount={shouldVirtualize ? processedRows.length + 1 : undefined}
            className={`table table-xs sm:table-compact w-full border border-base-300 bg-base-100 ${
              shouldVirtualize ? "" : "table-zebra"
            }`}
          >
            <thead className="sticky top-0 z-10 bg-base-200">
              {table.getHeaderGroups().map((headerGroup) => (
                <tr key={headerGroup.id} aria-rowindex={shouldVirtualize ? 1 : undefined}>
                  {headerGroup.headers.map((header) => {
                    const canSort = header.column.getCanSort();
                    const sortDirection = header.column.getIsSorted();
                    const metaClassName = header.column.columnDef.meta?.className;
                    const content = header.isPlaceholder ? null : <FlexRender header={header} />;
                    return (
                      <th
                        key={header.id}
                        scope="col"
                        className={`${metaClassName || "text-center"} text-sm px-2 sm:px-4`}
                        aria-sort={
                          sortDirection === "asc"
                            ? "ascending"
                            : sortDirection === "desc"
                              ? "descending"
                              : undefined
                        }
                      >
                        <div
                          className={`flex items-center gap-1 ${headerJustifyClass(metaClassName)}`}
                        >
                          {canSort ? (
                            <button
                              type="button"
                              onClick={header.column.getToggleSortingHandler()}
                              className="-mx-1 inline-flex min-w-0 cursor-pointer items-center gap-1 rounded-[var(--radius-field)] px-1 hover:text-base-content focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                            >
                              <span className="truncate max-w-[80px] sm:max-w-none">{content}</span>
                              <SortIcon direction={sortDirection} />
                            </button>
                          ) : (
                            <span className="truncate max-w-[80px] sm:max-w-none">{content}</span>
                          )}
                        </div>
                      </th>
                    );
                  })}
                </tr>
              ))}
            </thead>
            {shouldVirtualize ? (
              <VirtualizedDataTableBody
                rows={visibleRows}
                rowOffset={pageIndex * currentPageSize}
                columnCount={visibleColumnCount}
                getScrollElement={getScrollElement}
              />
            ) : (
              <DataTableBody rows={visibleRows} />
            )}
          </table>
        )}
      </div>

      {processedRows.length > 0 && (
        <DataTablePagination
          pageIndex={pageIndex}
          pageCount={table.getPageCount()}
          pageSize={currentPageSize}
          pageSizeOptions={sizeOptions}
          showPageSizeSelector={showPageSizeSelector}
          showAllOption={showAllOption || currentPageSize === ALL_ROWS_PAGE_SIZE}
          rowCount={processedRows.length}
          onPageIndexChange={(index) => table.setPageIndex(index)}
          onPageSizeChange={(size) => table.setPageSize(size)}
        />
      )}
    </div>
  );
}
