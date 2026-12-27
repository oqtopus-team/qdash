import type { Control } from "react-hook-form";
import { useWatch } from "react-hook-form";

import type { ProjectResponse } from "@/schemas";

import { resolveSourceSelection, type ProjectImportFormValues } from "./projectImportForm";
import { useProjectChipIds } from "./useProjectChipIds";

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

  const chips = useProjectChipIds(sourceProjectId);

  return {
    sourceProjectId,
    sourceChipId: resolveSourceSelection(chosenChipId, chips.chipIds),
    ...chips,
  };
}

export type ProjectImportSource = ReturnType<typeof useProjectImportSource>;
