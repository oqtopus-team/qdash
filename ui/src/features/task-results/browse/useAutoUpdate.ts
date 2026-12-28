import { useCallback, useState } from "react";

const AUTO_UPDATE_STORAGE_KEY = "qdash_task_results_auto_update";

/** Whether the list updates itself: as this browser chose last, and on without a choice. */
function readAutoUpdate(): boolean {
  try {
    return window.localStorage.getItem(AUTO_UPDATE_STORAGE_KEY) !== "false";
  } catch {
    // The browser denies storage.
    return true;
  }
}

/** The remembered choice between new results that appear by themselves and ones offered first. */
export function useAutoUpdate(): [boolean, (autoUpdate: boolean) => void] {
  const [autoUpdate, setAutoUpdate] = useState(readAutoUpdate);
  const choose = useCallback((next: boolean) => {
    setAutoUpdate(next);
    try {
      window.localStorage.setItem(AUTO_UPDATE_STORAGE_KEY, String(next));
    } catch {
      // Denied or full: the choice lasts until the view is left.
    }
  }, []);
  return [autoUpdate, choose];
}
