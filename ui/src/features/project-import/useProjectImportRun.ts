import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { getListChipsQueryKey } from "@/client/chip/chip";
import {
  getListProjectImportsQueryKey,
  useApplyProjectArchiveImport,
  useApplyProjectImport,
  usePreviewProjectArchiveImport,
  usePreviewProjectImport,
  useRepreviewProjectArchiveImport,
} from "@/client/projects/projects";
import { getApiErrorMessage, getApiErrorStatus } from "@/lib/utils/apiError";
import type {
  ProjectArchiveImportOptions,
  ProjectArchiveImportPreviewResponse,
  ProjectImportPreviewResponse,
  ProjectImportRecordResponse,
} from "@/schemas";

import type { ImportSelection } from "./projectImportForm";

type ProjectSelection = Extract<ImportSelection, { kind: "project" }>;
type ArchiveSelection = Extract<ImportSelection, { kind: "archive" }>;

/** A preview together with the selection it describes, which is what an import runs. */
type PreviewedImport =
  | { kind: "project"; selection: ProjectSelection; preview: ProjectImportPreviewResponse }
  | { kind: "archive"; selection: ArchiveSelection; preview: ProjectArchiveImportPreviewResponse };

/** An uploaded file the server keeps for 30 minutes, so previewing it again needs no upload. */
interface StagedArchive {
  file: File;
  archiveId: string;
}

const EXPIRED_ARCHIVE_MESSAGE =
  "The uploaded ZIP file has expired. Preview the ZIP file again before importing.";

/** Previews and runs imports into one project, from another project or from a ZIP file. */
export function useProjectImportRun(projectId: string) {
  const queryClient = useQueryClient();
  const { mutateAsync: previewProject } = usePreviewProjectImport();
  const { mutateAsync: applyProject } = useApplyProjectImport();
  const { mutateAsync: uploadArchive } = usePreviewProjectArchiveImport();
  const { mutateAsync: repreviewArchive } = useRepreviewProjectArchiveImport();
  const { mutateAsync: applyArchive } = useApplyProjectArchiveImport();

  const [pending, setPending] = useState<"preview" | "import" | null>(null);
  const [previewed, setPreviewed] = useState<PreviewedImport | null>(null);
  const [staged, setStaged] = useState<StagedArchive | null>(null);
  const [result, setResult] = useState<ProjectImportRecordResponse | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const clearOutcome = () => {
    setPreviewed(null);
    setResult(null);
    setErrorMessage(null);
  };

  const previewStaged = async (archiveId: string, options: ProjectArchiveImportOptions) => {
    try {
      return (await repreviewArchive({ projectId, archiveId, data: options })).data;
    } catch (error) {
      // An expired upload is replaced by uploading the file again.
      if (getApiErrorStatus(error) === 404) return null;
      throw error;
    }
  };

  const previewArchive = async ({ file, options }: ArchiveSelection) => {
    if (staged?.file === file) {
      const preview = await previewStaged(staged.archiveId, options);
      if (preview) return preview;
    }
    // The server discards an upload whose preview fails, so nothing is staged until it succeeds.
    setStaged(null);
    const response = await uploadArchive({
      projectId,
      data: { file, options: JSON.stringify(options) },
    });
    setStaged({ file, archiveId: response.data.archive_id });
    return response.data;
  };

  const runPreview = async (selection: ImportSelection) => {
    clearOutcome();
    setPending("preview");
    try {
      if (selection.kind === "archive") {
        setPreviewed({ kind: "archive", selection, preview: await previewArchive(selection) });
      } else {
        const response = await previewProject({ projectId, data: selection.request });
        setPreviewed({ kind: "project", selection, preview: response.data });
      }
    } catch (error) {
      setErrorMessage(getApiErrorMessage(error, "The import request failed"));
    } finally {
      setPending(null);
    }
  };

  // The token makes the server refuse the import if anything changed since this preview.
  const apply = (target: PreviewedImport) =>
    target.kind === "archive"
      ? applyArchive({
          projectId,
          data: {
            ...target.selection.options,
            archive_id: target.preview.archive_id,
            preview_token: target.preview.preview_token,
          },
        })
      : applyProject({
          projectId,
          data: { ...target.selection.request, preview_token: target.preview.preview_token },
        });

  /** Runs the previewed import; resolves to its record, or to null when it failed. */
  const runImport = async (): Promise<ProjectImportRecordResponse | null> => {
    if (!previewed) return null;
    const isArchive = previewed.kind === "archive";
    setErrorMessage(null);
    setPending("import");
    try {
      const record = (await apply(previewed)).data;
      setResult(record);
      // The server removes an archive once it is imported.
      if (isArchive) setStaged(null);
      return record;
    } catch (error) {
      if (isArchive && getApiErrorStatus(error) === 404) {
        setStaged(null);
        setErrorMessage(EXPIRED_ARCHIVE_MESSAGE);
      } else {
        setErrorMessage(getApiErrorMessage(error, "The import request failed"));
      }
      return null;
    } finally {
      // Success or failure, the preview no longer describes the destination: a failed import
      // can still have written values and recorded a failed audit entry.
      setPreviewed(null);
      setPending(null);
      void queryClient.invalidateQueries({ queryKey: getListProjectImportsQueryKey(projectId) });
      void queryClient.invalidateQueries({ queryKey: getListChipsQueryKey() });
    }
  };

  /** Forgets the preview, its outcome, and the staged upload, for a new source. */
  const discard = () => {
    clearOutcome();
    setStaged(null);
  };

  return { pending, previewed, result, errorMessage, runPreview, runImport, discard };
}
