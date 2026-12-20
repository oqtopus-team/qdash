import { useCallback, useState } from "react";

export type QubitMetricsRenderer = "grid" | "canvas";

export const QUBIT_RENDERER_STORAGE_KEY = "qdash:metrics:qubit:renderer";

function readStoredRenderer(): QubitMetricsRenderer {
  try {
    return localStorage.getItem(QUBIT_RENDERER_STORAGE_KEY) === "canvas" ? "canvas" : "grid";
  } catch {
    return "grid";
  }
}

/**
 * The qubit metrics renderer the user last chose on this browser: the DOM grid by default, or
 * the Canvas (Beta) viewer. Removing the stored key restores the grid.
 */
export function useQubitMetricsRenderer(): [
  QubitMetricsRenderer,
  (renderer: QubitMetricsRenderer) => void,
] {
  const [renderer, setRenderer] = useState<QubitMetricsRenderer>(readStoredRenderer);
  const update = useCallback((next: QubitMetricsRenderer) => {
    setRenderer(next);
    try {
      localStorage.setItem(QUBIT_RENDERER_STORAGE_KEY, next);
    } catch (error) {
      console.warn("Failed to save to localStorage:", QUBIT_RENDERER_STORAGE_KEY, error);
    }
  }, []);
  return [renderer, update];
}
