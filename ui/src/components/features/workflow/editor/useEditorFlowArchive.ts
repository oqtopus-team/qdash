"use client";

import { useState } from "react";

import { useFlowArchiveBatch } from "@/components/features/workflow/useFlowArchiveBatch";

/** Archive (after confirmation) and restore the workflow open in the editor's active pane. */
export function useEditorFlowArchive() {
  const [archiveTarget, setArchiveTarget] = useState<string | null>(null);
  const batch = useFlowArchiveBatch({ onDone: () => setArchiveTarget(null) });
  return {
    archiveTarget,
    requestArchive: (name: string) => setArchiveTarget(name),
    cancelArchive: () => setArchiveTarget(null),
    confirmArchive: () => {
      if (archiveTarget) batch.archive([archiveTarget]);
    },
    restore: (name: string) => batch.restore([name]),
    isPending: batch.pending !== undefined,
    isArchiving: batch.pending?.archived === true,
  };
}
