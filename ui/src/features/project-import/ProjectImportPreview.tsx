import { useState } from "react";

import { formatParameterValue } from "@/lib/formatParameterValue";
import type { ProjectImportPreviewItem, ProjectImportPreviewResponse } from "@/schemas";

type Action = ProjectImportPreviewItem["action"];

const ACTION_BADGE: Record<Action, { label: string; badge: string }> = {
  import: { label: "Import", badge: "badge-success" },
  conflict: { label: "Conflict", badge: "badge-warning" },
  unchanged: { label: "Unchanged", badge: "badge-ghost" },
  missing: { label: "Missing", badge: "badge-error" },
};

const ACTIONS: Action[] = ["import", "conflict", "unchanged", "missing"];

// Rendering thousands of parameter rows at once stalls the page; show a page at a time.
const ROW_LIMIT = 200;

function itemCount(preview: ProjectImportPreviewResponse, action: Action): number {
  const counts = preview.counts;
  if (action === "import") return counts.import_count ?? 0;
  if (action === "conflict") return counts.conflict_count ?? 0;
  if (action === "unchanged") return counts.unchanged_count ?? 0;
  return counts.missing_count ?? 0;
}

function formatValue(item: ProjectImportPreviewItem, side: "source" | "destination"): string {
  const value = side === "source" ? item.source_value : item.destination_value;
  if (item.target_type === "chip") {
    if (value === null || value === undefined || typeof value !== "object") return "-";
    const { size, topology_id: topology } = value as { size?: unknown; topology_id?: unknown };
    return `${formatParameterValue(size)} qubits, ${formatParameterValue(topology)}`;
  }
  return formatParameterValue(value, side === "source" ? item.source_unit : item.destination_unit);
}

function targetLabel(item: ProjectImportPreviewItem): string {
  if (item.target_type === "chip") return "Chip metadata";
  return `${item.target_type === "qubit" ? "Q" : "C"} ${item.qid}`;
}

interface ProjectImportPreviewProps {
  preview: ProjectImportPreviewResponse;
  /** The form no longer matches the previewed selection. */
  stale: boolean;
  importing: boolean;
  onImport: () => void;
}

/** Counts and per-item actions of a previewed import, with the control that runs it. */
export function ProjectImportPreview({
  preview,
  stale,
  importing,
  onImport,
}: ProjectImportPreviewProps) {
  const [filter, setFilter] = useState<Action | "all">("all");
  const [showAll, setShowAll] = useState(false);
  const items =
    filter === "all" ? preview.items : preview.items.filter((item) => item.action === filter);
  const visible = showAll ? items : items.slice(0, ROW_LIMIT);
  const conflicts = preview.counts.conflict_count ?? 0;
  const writes =
    (preview.counts.import_count ?? 0) + (preview.conflict_policy === "overwrite" ? conflicts : 0);
  // With no new values to write, an import can still finish the lineage, provenance, and
  // history an earlier failed import left incomplete for unchanged values.
  const canRerun = writes === 0 && (preview.counts.unchanged_count ?? 0) > 0;

  return (
    <section aria-labelledby="project-import-preview-heading" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 id="project-import-preview-heading" className="text-base font-semibold">
          Preview: {preview.source_chip_id} into {preview.target_chip_id}
          {!preview.target_chip_exists && (
            <span className="badge badge-info badge-soft ml-2 align-middle">New chip</span>
          )}
        </h3>
        <div role="group" aria-label="Filter by action" className="join">
          <button
            type="button"
            className={`btn btn-xs join-item ${filter === "all" ? "btn-active" : ""}`}
            aria-pressed={filter === "all"}
            onClick={() => setFilter("all")}
          >
            All {preview.items.length}
          </button>
          {ACTIONS.map((action) => (
            <button
              key={action}
              type="button"
              className={`btn btn-xs join-item ${filter === action ? "btn-active" : ""}`}
              aria-pressed={filter === action}
              onClick={() => setFilter(action)}
            >
              {ACTION_BADGE[action].label} {itemCount(preview, action)}
            </button>
          ))}
        </div>
      </div>

      {conflicts > 0 && (
        <div role="note" className="alert alert-warning alert-soft text-sm">
          {preview.conflict_policy === "overwrite"
            ? `${conflicts} destination value(s) differ from the source and will be overwritten.`
            : `${conflicts} destination value(s) differ from the source and will be kept.`}
        </div>
      )}

      <div className="max-h-96 overflow-auto rounded-lg border border-base-300">
        <table className="table table-sm table-pin-rows">
          <thead>
            <tr>
              <th scope="col">Target</th>
              <th scope="col">Parameter</th>
              <th scope="col">Action</th>
              <th scope="col">Source</th>
              <th scope="col">Destination</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((item) => (
              <tr key={`${item.target_type}:${item.qid}:${item.parameter_name}`}>
                <td className="font-mono whitespace-nowrap">{targetLabel(item)}</td>
                <td className="font-mono">{item.parameter_name || "-"}</td>
                <td>
                  <span
                    className={`badge badge-sm ${ACTION_BADGE[item.action].badge}`}
                    title={item.reason}
                  >
                    {ACTION_BADGE[item.action].label}
                  </span>
                </td>
                <td className="font-mono">{formatValue(item, "source")}</td>
                <td className="font-mono">{formatValue(item, "destination")}</td>
              </tr>
            ))}
            {visible.length === 0 && (
              <tr>
                <td colSpan={5} className="text-center text-base-content/60">
                  No items.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {items.length > visible.length && (
        <button
          type="button"
          className="btn btn-ghost btn-sm w-fit"
          onClick={() => setShowAll(true)}
        >
          Show all {items.length} items
        </button>
      )}

      <div className="flex flex-wrap items-center justify-end gap-3">
        {stale && (
          <p role="status" className="text-sm text-warning">
            The selection changed. Preview again before importing.
          </p>
        )}
        {canRerun && (
          <p id="project-import-rerun-help" className="text-sm text-base-content/60">
            No new values. Run the import again to complete records an earlier failed import left
            unfinished.
          </p>
        )}
        <button
          type="button"
          className="btn btn-primary"
          disabled={stale || importing || (writes === 0 && !canRerun)}
          aria-describedby={canRerun ? "project-import-rerun-help" : undefined}
          onClick={onImport}
        >
          {importing
            ? "Importing…"
            : canRerun
              ? "Run import again"
              : writes === 0
                ? "Nothing to import"
                : `Import ${writes} item(s)`}
        </button>
      </div>
    </section>
  );
}
