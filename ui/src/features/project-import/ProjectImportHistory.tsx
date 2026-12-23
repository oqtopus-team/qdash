import { useListProjectImports } from "@/client/projects/projects";
import type { ProjectResponse } from "@/schemas";
import { formatDateTime } from "@/lib/utils/datetime";

interface ProjectImportHistoryProps {
  projectId: string;
  projects: ProjectResponse[];
}

/** The destination project's recent imports, newest first. */
export function ProjectImportHistory({ projectId, projects }: ProjectImportHistoryProps) {
  const importsQuery = useListProjectImports(projectId, undefined, {
    query: { retry: false },
  });
  const records = importsQuery.data?.data.imports ?? [];
  const projectName = (id: string) =>
    projects.find((project) => project.project_id === id)?.name ?? id;

  return (
    <section aria-labelledby="project-import-history-heading" className="flex flex-col gap-3">
      <h3 id="project-import-history-heading" className="text-base font-semibold">
        Recent imports
      </h3>
      {importsQuery.isLoading ? (
        <p className="text-sm text-base-content/60">Loading imports…</p>
      ) : importsQuery.isError ? (
        <p className="text-sm text-error">Could not load the import history.</p>
      ) : records.length === 0 ? (
        <p className="text-sm text-base-content/60">No imports into this project yet.</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-base-300">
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
                    {projectName(record.source_project_id)} /{" "}
                    <span className="font-mono">{record.source_chip_id}</span>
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
      )}
    </section>
  );
}
