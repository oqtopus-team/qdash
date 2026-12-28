import type { McpUsageTotals } from "@/schemas";

import {
  formatBytes,
  formatCount,
  formatMilliseconds,
  formatRate,
} from "@/features/admin/mcpUsage";

interface McpUsageKpisProps {
  totals: McpUsageTotals;
  oversizedThresholdBytes: number;
}

/** Headline numbers of the window, each rate with the counts it comes from. */
export function McpUsageKpis({ totals, oversizedThresholdBytes }: McpUsageKpisProps) {
  const calls = totals.call_count;
  const checked = totals.truncation_known_count;
  const kpis = [
    {
      title: "Total calls",
      value: formatCount(calls),
      detail: `Mean duration ${formatMilliseconds(totals.avg_duration_ms)}`,
    },
    {
      title: "Error rate",
      value: formatRate(totals.error_count, calls),
      detail: `${formatCount(totals.error_count)} of ${formatCount(calls)} calls`,
      tone: totals.error_count > 0 ? "text-error" : "",
    },
    {
      title: "Truncation rate",
      value: formatRate(totals.truncated_count, checked),
      detail:
        checked === 0
          ? "No calls checked"
          : `${formatCount(totals.truncated_count)} of ${formatCount(checked)} checked calls`,
      tone: totals.truncated_count > 0 ? "text-warning" : "",
    },
    {
      title: "Oversized responses",
      value: formatCount(totals.oversized_count),
      detail: `${formatRate(totals.oversized_count, calls)} of calls, ${formatBytes(oversizedThresholdBytes)} or more`,
      tone: totals.oversized_count > 0 ? "text-warning" : "",
    },
    {
      title: "Retries",
      value: formatCount(totals.retry_count),
      detail: `${formatRate(totals.retry_count, calls)} of calls`,
    },
    {
      title: "Max response size",
      value: formatBytes(totals.max_response_bytes),
      detail: `Mean ${formatBytes(
        totals.avg_response_bytes === null ? null : Math.round(totals.avg_response_bytes),
      )}`,
    },
  ];

  return (
    <ul
      aria-label="MCP usage totals"
      className="grid grid-cols-2 gap-3 md:grid-cols-3 2xl:grid-cols-6"
    >
      {kpis.map(({ title, value, detail, tone = "" }) => (
        <li key={title} className="stats border border-base-300 bg-base-100">
          <div className="stat p-4">
            <div className="stat-title text-base-content/80">{title}</div>
            <div className={`stat-value tabular-nums ${tone}`}>{value}</div>
            <div className="stat-desc whitespace-normal text-base-content/80">{detail}</div>
          </div>
        </li>
      ))}
    </ul>
  );
}
