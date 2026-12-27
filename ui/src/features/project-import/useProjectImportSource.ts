import type { Control } from "react-hook-form";
import { useWatch } from "react-hook-form";

import { useListChips } from "@/client/chip/chip";
import type { ProjectResponse } from "@/schemas";

import { resolveSourceSelection, type ProjectImportFormValues } from "./projectImportForm";

/**
 * The source the form shows: the user's choice, or the only eligible project or chip when
 * nothing is chosen. It is derived rather than written to the form, so the caller commits it
 * on submit.
 */
export function useProjectImportSource(
  control: Control<ProjectImportFormValues>,
  sourceProjects: ProjectResponse[],
) {
  const chosenProjectId = useWatch({ control, name: "sourceProjectId" });
  const chosenChipId = useWatch({ control, name: "sourceChipId" });
  const sourceProjectId = resolveSourceSelection(
    chosenProjectId,
    sourceProjects.map((project) => project.project_id),
  );

  // /chips reads the project from X-Project-Id, so the key must carry the source project.
  const chipsQuery = useListChips({
    query: {
      queryKey: ["/chips", "project-import-source", sourceProjectId],
      enabled: sourceProjectId !== "",
      retry: false,
    },
    request: { headers: { "X-Project-Id": sourceProjectId } },
  });
  const chipIds =
    sourceProjectId === "" ? [] : (chipsQuery.data?.data.chips ?? []).map((chip) => chip.chip_id);

  return {
    sourceProjectId,
    sourceChipId: resolveSourceSelection(chosenChipId, chipIds),
    chipIds,
    chipsLoading: chipsQuery.isLoading,
    chipsError: chipsQuery.isError,
  };
}

export type ProjectImportSource = ReturnType<typeof useProjectImportSource>;
