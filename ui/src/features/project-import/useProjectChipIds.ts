import { useListChips } from "@/client/chip/chip";

/** Chip IDs of one project, which need not be the current one; an empty ID loads nothing. */
export function useProjectChipIds(projectId: string) {
  // /chips reads the project from X-Project-Id, so the key must carry the project.
  const chipsQuery = useListChips({
    query: {
      queryKey: ["/chips", "calibration-transfer", projectId],
      enabled: projectId !== "",
      retry: false,
    },
    request: { headers: { "X-Project-Id": projectId } },
  });
  return {
    chipIds: projectId === "" ? [] : (chipsQuery.data?.data.chips ?? []).map((c) => c.chip_id),
    chipsLoading: chipsQuery.isLoading,
    chipsError: chipsQuery.isError,
  };
}
