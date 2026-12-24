import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from "lucide-react";
import type { LucideIcon } from "lucide-react";

import { ALL_ROWS_PAGE_SIZE } from "./tableModel";

interface DataTablePaginationProps {
  pageIndex: number;
  pageCount: number;
  pageSize: number;
  pageSizeOptions: number[];
  showPageSizeSelector: boolean;
  showAllOption: boolean;
  rowCount: number;
  onPageIndexChange: (pageIndex: number) => void;
  onPageSizeChange: (pageSize: number) => void;
}

interface PageButtonProps {
  label: string;
  icon: LucideIcon;
  disabled: boolean;
  onClick: () => void;
}

function PageButton({ label, icon: Icon, disabled, onClick }: PageButtonProps) {
  return (
    <button
      type="button"
      className="join-item btn btn-xs sm:btn-sm btn-square"
      aria-label={label}
      title={label}
      disabled={disabled}
      onClick={onClick}
    >
      <Icon className="h-4 w-4" aria-hidden="true" />
    </button>
  );
}

/** Row range summary, page-size selector, and first/previous/next/last page controls. */
export function DataTablePagination({
  pageIndex,
  pageCount,
  pageSize,
  pageSizeOptions,
  showPageSizeSelector,
  showAllOption,
  rowCount,
  onPageIndexChange,
  onPageSizeChange,
}: DataTablePaginationProps) {
  const start = rowCount === 0 ? 0 : pageIndex * pageSize + 1;
  const end = Math.min(rowCount, (pageIndex + 1) * pageSize);
  const lastPageIndex = Math.max(0, pageCount - 1);
  const canPrevious = pageIndex > 0;
  const canNext = pageIndex < lastPageIndex;

  return (
    <div className="mt-4 flex flex-col items-center justify-between gap-2 px-4 sm:flex-row sm:px-0">
      <div className="flex items-center gap-3 text-sm text-base-content/70">
        <span>
          {start}–{end} of {rowCount}
        </span>
        {showPageSizeSelector && (
          <label className="flex items-center gap-2">
            <span className="whitespace-nowrap">Rows per page</span>
            <select
              className="select select-xs sm:select-sm w-auto"
              value={pageSize}
              onChange={(event) => onPageSizeChange(Number(event.target.value))}
            >
              {pageSizeOptions.map((size) => (
                <option key={size} value={size}>
                  {size}
                </option>
              ))}
              {showAllOption && <option value={ALL_ROWS_PAGE_SIZE}>All</option>}
            </select>
          </label>
        )}
      </div>

      {pageCount > 1 && (
        <nav aria-label="Pagination" className="flex items-center gap-2">
          <div className="join">
            <PageButton
              label="First page"
              icon={ChevronsLeft}
              disabled={!canPrevious}
              onClick={() => onPageIndexChange(0)}
            />
            <PageButton
              label="Previous page"
              icon={ChevronLeft}
              disabled={!canPrevious}
              onClick={() => onPageIndexChange(pageIndex - 1)}
            />
          </div>
          <span className="text-sm tabular-nums text-base-content/70" aria-live="polite">
            Page {pageIndex + 1} of {pageCount}
          </span>
          <div className="join">
            <PageButton
              label="Next page"
              icon={ChevronRight}
              disabled={!canNext}
              onClick={() => onPageIndexChange(pageIndex + 1)}
            />
            <PageButton
              label="Last page"
              icon={ChevronsRight}
              disabled={!canNext}
              onClick={() => onPageIndexChange(lastPageIndex)}
            />
          </div>
        </nav>
      )}
    </div>
  );
}
