import { useState } from "react";

import { ArrowRight } from "lucide-react";

import { formatParameterValue } from "@/lib/formatParameterValue";
import { formatDateTime } from "@/lib/utils/datetime";
import type {
  ProjectArchiveImportPreviewResponse,
  ProjectImportPreviewItem,
  ProjectImportPreviewResponse,
} from "@/schemas";

import { DisclosureButton } from "./DisclosureButton";
import { importSourceProjectName } from "./projectImportForm";

type Action = ProjectImportPreviewItem["action"];

const ACTION_BADGE: Record<Action, { label: string; badge: string }> = {
  import: { label: "Import", badge: "badge-success" },
  conflict: { label: "Conflict", badge: "badge-warning" },
  unchanged: { label: "Unchanged", badge: "badge-ghost" },
  missing: { label: "Missing", badge: "badge-error" },
};

const ACTIONS: Action[] = ["import", "conflict", "unchanged", "missing"];

// Rendering thousands of parameter rows at once stalls the page; show a page at a time.
const PAGE_SIZE = 50;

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

/** Per-item differences of a preview, filtered by action and rendered one page at a time. */
function PreviewDetails({ preview }: { preview: ProjectImportPreviewResponse }) {
  const [filter, setFilter] = useState<Action | "all">("all");
  const [page, setPage] = useState(0);
  const items =
    filter === "all" ? preview.items : preview.items.filter((item) => item.action === filter);
  const start = page * PAGE_SIZE;
  const visible = items.slice(start, start + PAGE_SIZE);
  const selectFilter = (next: Action | "all") => {
    setFilter(next);
    setPage(0);
  };

  return (
    <div className="flex flex-col gap-3">
      <div role="group" aria-label="Filter by action" className="join flex-wrap">
        <button
          type="button"
          className={`btn btn-xs join-item ${filter === "all" ? "btn-active" : ""}`}
          aria-pressed={filter === "all"}
          onClick={() => selectFilter("all")}
        >
          All {preview.items.length}
        </button>
        {ACTIONS.map((action) => (
          <button
            key={action}
            type="button"
            className={`btn btn-xs join-item ${filter === action ? "btn-active" : ""}`}
            aria-pressed={filter === action}
            onClick={() => selectFilter(action)}
          >
            {ACTION_BADGE[action].label} {itemCount(preview, action)}
          </button>
        ))}
      </div>

      <div
        key={`${filter}:${page}`}
        role="region"
        aria-label="Detailed changes"
        tabIndex={0}
        className="max-h-96 overflow-auto rounded-box border border-base-300"
      >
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
                  {(item.problem || item.blocked) && (
                    <p className="mt-1 text-xs text-error">{item.problem ?? item.reason}</p>
                  )}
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
      {items.length > PAGE_SIZE && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p aria-live="polite" className="text-sm text-base-content/60 tabular-nums">
            Showing {start + 1}–{start + visible.length} of {items.length}
          </p>
          <div role="group" aria-label="Detailed changes pages" className="join">
            <button
              type="button"
              className="btn btn-sm join-item"
              disabled={page === 0}
              onClick={() => setPage(page - 1)}
            >
              Previous
            </button>
            <button
              type="button"
              className="btn btn-sm join-item"
              disabled={start + PAGE_SIZE >= items.length}
              onClick={() => setPage(page + 1)}
            >
              Next
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

interface ProjectImportPreviewProps {
  preview: ProjectImportPreviewResponse | ProjectArchiveImportPreviewResponse;
  /** Name of a project of this deployment. */
  projectName: (projectId: string) => string;
  /** The form no longer matches the previewed selection. */
  stale: boolean;
  importing: boolean;
  onImport: () => void;
}

/**
 * Summary of a previewed import with the control that runs it. Warnings stay outside the
 * collapsible details, so they are never hidden.
 */
export function ProjectImportPreview({
  preview,
  projectName,
  stale,
  importing,
  onImport,
}: ProjectImportPreviewProps) {
  const archive =
    "source_kind" in preview && preview.source_kind === "archive" ? preview : undefined;
  const [showDetails, setShowDetails] = useState(false);
  const conflicts = preview.counts.conflict_count ?? 0;
  const overwrite = preview.conflict_policy === "overwrite";
  // Items the server would try to write; a blocked one, such as an incompatible unit, never is.
  const selected = preview.items.filter(
    (item) =>
      !item.blocked && (item.action === "import" || (overwrite && item.action === "conflict")),
  );
  // One invalid value among them makes the server refuse the whole import. Elsewhere, such as
  // on a skipped conflict, it is harmless.
  const problemWrites = selected.filter((item) => item.problem).length;
  const otherProblems = preview.items.filter((item) => item.problem).length - problemWrites;
  const writes = selected.length - problemWrites;
  const overwrites = selected.filter((item) => item.action === "conflict" && !item.problem).length;
  const blocked = preview.items.filter((item) => item.blocked).length;
  const conflictNotes = [
    overwrite
      ? overwrites > 0 &&
        `${overwrites} destination value(s) differ from the source and will be overwritten.`
      : conflicts > 0 &&
        `${conflicts} destination value(s) differ from the source and will be kept.`,
    blocked > 0 && `${blocked} value(s) in an incompatible unit are always kept.`,
  ].filter(Boolean);
  // An import also finishes the lineage, provenance, and history an earlier interrupted import
  // left incomplete for unchanged values, even with no new values to write.
  const repairs = preview.repair_count ?? 0;
  const canRerun = selected.length === 0 && repairs > 0;

  return (
    <section aria-labelledby="project-import-preview-heading" className="flex flex-col gap-4">
      <div className="flex flex-col gap-2">
        <h3 id="project-import-preview-heading" className="text-sm font-medium">
          Import preview
        </h3>
        <p className="flex flex-wrap items-center gap-2 text-sm">
          {archive && <span className="badge badge-outline badge-sm">ZIP</span>}
          <span className="min-w-0 break-words">
            {importSourceProjectName(preview, projectName)} /{" "}
            <span className="font-mono">{preview.source_chip_id}</span>
          </span>
          <ArrowRight className="size-4 shrink-0 text-base-content/60" aria-hidden="true" />
          <span className="sr-only">to</span>
          <span className="min-w-0 break-words">
            {projectName(preview.destination_project_id)} /{" "}
            <span className="font-mono">{preview.target_chip_id}</span>
          </span>
          {!preview.target_chip_exists && (
            <span className="badge badge-info badge-soft badge-sm">New chip</span>
          )}
        </p>
        {archive && (
          <p className="text-sm text-base-content/70">
            Exported {formatDateTime(archive.exported_at)}
          </p>
        )}
        <ul aria-label="Preview counts" className="flex flex-wrap gap-2">
          {ACTIONS.map((action) => {
            const count = itemCount(preview, action);
            return (
              <li
                key={action}
                className={`badge tabular-nums ${count > 0 ? ACTION_BADGE[action].badge : "badge-ghost"}`}
              >
                {ACTION_BADGE[action].label} {count}
              </li>
            );
          })}
        </ul>
        <p className="text-sm text-base-content/70">
          Policy: {overwrite ? "Overwrite conflicting values" : "Skip conflicting values"}
        </p>
      </div>

      {stale && (
        <div role="status" className="alert alert-warning alert-soft text-sm">
          The selection changed. Preview again before importing.
        </div>
      )}

      {conflictNotes.length > 0 && (
        <div role="note" className="alert alert-warning alert-soft text-sm">
          {conflictNotes.join(" ")}
        </div>
      )}

      {problemWrites > 0 && (
        <div role="alert" className="alert alert-error alert-soft text-sm">
          Import blocked: {problemWrites} selected value(s) cannot be imported, such as NaN or
          infinity. Fix them in the source project or leave them out of the selection, then preview
          again.
        </div>
      )}

      {otherProblems > 0 && (
        <div role="note" className="alert alert-warning alert-soft text-sm">
          {otherProblems} invalid source value(s), such as NaN or infinity, will not be written.
        </div>
      )}

      {repairs > 0 && !canRerun && (
        <div role="note" className="alert alert-info alert-soft text-sm">
          This import will also complete unfinished records left by an earlier interrupted import.
        </div>
      )}

      <div className="flex flex-col gap-3">
        <DisclosureButton
          flush
          expanded={showDetails}
          controls="project-import-details"
          onToggle={() => setShowDetails(!showDetails)}
        >
          View detailed changes
        </DisclosureButton>
        <div id="project-import-details" hidden={!showDetails}>
          {showDetails && <PreviewDetails preview={preview} />}
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-end gap-3">
        {canRerun && (
          <p id="project-import-rerun-help" className="text-sm text-base-content/60">
            No new values. Run the import again to complete records an earlier failed import left
            unfinished.
          </p>
        )}
        <button
          type="button"
          className="btn btn-primary w-full sm:w-auto"
          disabled={stale || importing || problemWrites > 0 || (writes === 0 && !canRerun)}
          aria-describedby={canRerun ? "project-import-rerun-help" : undefined}
          onClick={onImport}
        >
          {importing
            ? "Importing…"
            : canRerun
              ? "Run import again"
              : writes === 0
                ? "Nothing to import"
                : `Import ${writes} ${writes === 1 ? "item" : "items"}`}
        </button>
      </div>
    </section>
  );
}
