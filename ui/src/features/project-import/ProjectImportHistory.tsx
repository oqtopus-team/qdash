import { useState } from "react";

import { useListProjectImports } from "@/client/projects/projects";
import { formatDateTime } from "@/lib/utils/datetime";

import { DisclosureButton } from "./DisclosureButton";
import { importSourceProjectName } from "./projectImportForm";

interface ProjectImportHistoryProps {
  projectId: string;
  projectName: (projectId: string) => string;
  /** Whether the table is open until the user toggles it. */
  defaultExpanded: boolean;
}

/** The destination project's recent imports, newest first, summarized while collapsed. */
export function ProjectImportHistory({
  projectId,
  projectName,
  defaultExpanded,
}: ProjectImportHistoryProps) {
  const importsQuery = useListProjectImports(projectId, undefined, {
    query: { retry: false },
  });
  const records = importsQuery.data?.data.imports ?? [];
  const [toggled, setToggled] = useState<boolean | null>(null);
  const expanded = toggled ?? defaultExpanded;
  const latest = records.length > 0 ? records[0] : undefined;
  const failed = records.filter((record) => record.status === "failed").length;
  const running = records.filter((record) => record.status === "running").length;

  return (
    <section
      aria-labelledby="project-import-history-heading"
      className="flex flex-col gap-3 border-t border-base-300 pt-4"
    >
      <div className="flex flex-wrap items-center gap-2">
        <h3 id="project-import-history-heading" className="text-sm font-medium">
          Recent imports
        </h3>
        {latest && (
          <>
            <span className="badge badge-ghost badge-sm tabular-nums">{records.length}</span>
            {failed > 0 && <span className="badge badge-error badge-sm">Failed {failed}</span>}
            {running > 0 && <span className="badge badge-warning badge-sm">Running {running}</span>}
            <div className="ml-auto">
              <DisclosureButton
                expanded={expanded}
                controls="project-import-history-table"
                onToggle={() => setToggled(!expanded)}
              >
                {expanded ? "Hide history" : "Show history"}
              </DisclosureButton>
            </div>
          </>
        )}
      </div>
      {importsQuery.isLoading ? (
        <p className="text-sm text-base-content/60">Loading imports…</p>
      ) : importsQuery.isError ? (
        <p role="alert" className="text-sm text-error">
          Could not load the import history.
        </p>
      ) : !latest ? (
        <p className="text-sm text-base-content/60">No imports into this project yet.</p>
      ) : (
        <>
          {!expanded && (
            <p className="text-xs break-words text-base-content/60">
              Latest:{" "}
              {latest.source_kind === "archive" && (
                <>
                  <span className="badge badge-outline badge-xs">ZIP</span>{" "}
                </>
              )}
              {importSourceProjectName(latest, projectName)} / {latest.source_chip_id} into{" "}
              {latest.target_chip_id}, {formatDateTime(latest.imported_at)}
            </p>
          )}
          <div
            id="project-import-history-table"
            hidden={!expanded}
            role="region"
            aria-label="Import history"
            tabIndex={0}
            className="overflow-x-auto rounded-box border border-base-300"
          >
            <table className="table table-sm">
              <thead>
                <tr>
                  <th scope="col">Imported</th>
                  <th scope="col">Source</th>
                  <th scope="col">Destination chip</th>
                  <th scope="col">By</th>
                  <th scope="col">Applied</th>
                  <th scope="col">Skipped</th>
                </tr>
              </thead>
              <tbody>
                {records.map((record) => (
                  <tr key={record.import_id}>
                    <td className="whitespace-nowrap">{formatDateTime(record.imported_at)}</td>
                    <td>
                      {record.source_kind === "archive" && (
                        <span className="badge badge-outline badge-sm mr-2">ZIP</span>
                      )}
                      {importSourceProjectName(record, projectName)} /{" "}
                      <span className="font-mono">{record.source_chip_id}</span>
                      {record.exported_at && (
                        <p className="text-xs text-base-content/60">
                          Exported {formatDateTime(record.exported_at)}
                        </p>
                      )}
                    </td>
                    <td className="font-mono">{record.target_chip_id}</td>
                    <td>{record.actor}</td>
                    <td>
                      {record.counts.applied_count ?? 0}
                      {record.status === "failed" && (
                        <span className="badge badge-error badge-sm ml-2">Failed</span>
                      )}
                      {record.status === "running" && (
                        <span className="badge badge-warning badge-sm ml-2">Running</span>
                      )}
                    </td>
                    <td>{record.counts.skipped_count ?? 0}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
