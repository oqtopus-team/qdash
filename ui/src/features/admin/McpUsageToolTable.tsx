import { ArrowDown, ArrowUpDown } from "lucide-react";

import type { GetAdminMcpUsageSummarySortBy, McpUsageItem } from "@/schemas";

import {
  NO_VALUE,
  formatBytes,
  formatCount,
  formatMilliseconds,
  formatRate,
} from "@/features/admin/mcpUsage";

export type McpUsageSort = NonNullable<GetAdminMcpUsageSummarySortBy>;

interface McpUsageToolTableProps {
  items: McpUsageItem[];
  /** Rows before the API's limit was applied. */
  totalItems: number;
  sortBy: McpUsageSort;
  /** The rows are still in their previous order. */
  isSorting: boolean;
  onSortChange: (sortBy: McpUsageSort) => void;
  /** The tool the charts are limited to. */
  selectedTool: string | null;
  onToolSelect: (tool: string | null) => void;
}

const COLUMNS: { label: string; sort?: McpUsageSort; numeric?: boolean }[] = [
  { label: "Tool" },
  { label: "Calls", sort: "calls", numeric: true },
  { label: "Errors", sort: "errors", numeric: true },
  { label: "Truncated", sort: "truncation", numeric: true },
  { label: "Oversized", sort: "oversized", numeric: true },
  { label: "Retries", numeric: true },
  { label: "Mean / max duration", numeric: true },
  { label: "Max size", sort: "max_response_bytes", numeric: true },
  { label: "Version / clients" },
];

function topError(counts: McpUsageItem["error_counts"]): string | null {
  const [top] = Object.entries(counts).sort(([, a], [, b]) => b - a);
  return top ? `${top[0]} ×${formatCount(top[1])}` : null;
}

function UsageRow({
  item,
  isSelected,
  onToolSelect,
}: {
  item: McpUsageItem;
  isSelected: boolean;
  onToolSelect: McpUsageToolTableProps["onToolSelect"];
}) {
  const error = topError(item.error_counts);
  return (
    <tr className={isSelected ? "bg-base-200" : ""}>
      <td>
        <button
          type="button"
          className="link link-hover font-mono"
          aria-pressed={isSelected}
          title={isSelected ? "Show all tools in the charts" : "Show only this tool in the charts"}
          onClick={() => onToolSelect(isSelected ? null : item.tool)}
        >
          {item.tool}
        </button>
        <div className="text-xs text-base-content/80">{item.source}</div>
      </td>
      <td className="text-right tabular-nums">{formatCount(item.call_count)}</td>
      <td className="text-right tabular-nums">
        <div>
          {formatCount(item.error_count)}{" "}
          <span className="text-xs text-base-content/80">
            ({formatRate(item.error_count, item.call_count)})
          </span>
        </div>
        {error && <span className="badge badge-error badge-soft badge-sm">{error}</span>}
      </td>
      <td className="text-right tabular-nums">
        {item.truncation_known_count === 0 ? (
          <span title="No calls checked for truncation">{NO_VALUE}</span>
        ) : (
          `${formatCount(item.truncated_count)} / ${formatCount(item.truncation_known_count)}`
        )}
      </td>
      <td className="text-right tabular-nums">{formatCount(item.oversized_count)}</td>
      <td className="text-right tabular-nums">{formatCount(item.retry_count)}</td>
      <td className="text-right whitespace-nowrap tabular-nums">
        {formatMilliseconds(item.avg_duration_ms)} / {formatMilliseconds(item.max_duration_ms)}
      </td>
      <td className="text-right whitespace-nowrap tabular-nums">
        {formatBytes(item.max_response_bytes)}
      </td>
      <td>
        <span className="font-mono">{item.mcp_version}</span>
        <div className="text-xs text-base-content/80">
          {item.client_names.join(", ") || "Unknown client"}
        </div>
      </td>
    </tr>
  );
}

/** Usage by tool, source, and server version, ranked by the API; a tool's name filters the charts. */
export function McpUsageToolTable({
  items,
  totalItems,
  sortBy,
  isSorting,
  onSortChange,
  selectedTool,
  onToolSelect,
}: McpUsageToolTableProps) {
  return (
    <section className="card card-border bg-base-100" aria-labelledby="mcp-usage-tools-title">
      <div className="card-body gap-4 p-4">
        <div>
          <div className="flex items-center gap-2">
            <h2 id="mcp-usage-tools-title" className="text-sm font-medium">
              Tool breakdown
            </h2>
            {isSorting && (
              <span role="status" className="inline-flex">
                <span className="loading loading-spinner loading-xs" aria-hidden="true" />
                <span className="sr-only">Sorting tools</span>
              </span>
            )}
          </div>
          <p className="mt-1 text-xs text-base-content/80">
            Select a tool to show only its calls in the charts
            {items.length < totalItems &&
              `. Showing the first ${formatCount(items.length)} of ${formatCount(totalItems)} rows`}
          </p>
        </div>
        <div className="overflow-x-auto rounded-box border border-base-300">
          <table className="table table-sm" aria-labelledby="mcp-usage-tools-title">
            <thead>
              <tr>
                {COLUMNS.map(({ label, sort, numeric }) => {
                  const isSorted = sort !== undefined && sort === sortBy;
                  const SortIcon = isSorted ? ArrowDown : ArrowUpDown;
                  return (
                    <th
                      key={label}
                      scope="col"
                      // The shared table style fades headers below a readable contrast.
                      className={`opacity-100! ${numeric ? "text-right" : ""}`}
                      aria-sort={isSorted ? "descending" : undefined}
                    >
                      {sort ? (
                        <button
                          type="button"
                          className={`btn btn-ghost btn-xs text-base-content ${isSorted ? "btn-active" : ""}`}
                          onClick={() => onSortChange(sort)}
                        >
                          {label}
                          <SortIcon data-icon="inline-end" aria-hidden="true" />
                        </button>
                      ) : (
                        label
                      )}
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <UsageRow
                  key={`${item.tool}:${item.source}:${item.mcp_version}`}
                  item={item}
                  isSelected={item.tool === selectedTool}
                  onToolSelect={onToolSelect}
                />
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}
