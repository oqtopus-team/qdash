import { useState } from "react";

import { getApiErrorMessage } from "@/lib/utils/apiError";

/**
 * Runs the save or delete of a note editor and keeps the message of a failed one, so an event
 * handler never leaves a rejected request unhandled. The editor stays as it is after a failure:
 * put the state changes of a success last in `save`.
 */
export function useNoteSave() {
  const [error, setError] = useState<string | null>(null);

  const run = async (save: () => Promise<void>): Promise<void> => {
    setError(null);
    try {
      await save();
    } catch (reason) {
      setError(getApiErrorMessage(reason, "Failed to save note."));
    }
  };

  return { error, run, clearError: () => setError(null) };
}
