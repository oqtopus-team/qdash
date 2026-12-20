import { useCallback, useSyncExternalStore } from "react";

export type ChipGridRenderer = "grid" | "canvas";

export const CHIP_GRID_RENDERER_STORAGE_KEY = "qdash:chip-grid:renderer";
/** The Metrics page's qubit-only key from the first Canvas (Beta) release; read as a fallback. */
export const LEGACY_QUBIT_RENDERER_STORAGE_KEY = "qdash:metrics:qubit:renderer";

const listeners = new Set<() => void>();
/**
 * The choice made in this tab when storage could not keep it, which wins over storage. Without
 * it a failed write (quota, restricted storage) would leave storage, and so the screen, on the
 * old renderer. Once storage holds the choice, storage alone decides again, so a change made
 * elsewhere (another tab, a cleared site storage) still shows.
 */
let inMemoryRenderer: ChipGridRenderer | null = null;

function readStorage(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function readRenderer(): ChipGridRenderer {
  if (inMemoryRenderer !== null) return inMemoryRenderer;
  const stored =
    readStorage(CHIP_GRID_RENDERER_STORAGE_KEY) ?? readStorage(LEGACY_QUBIT_RENDERER_STORAGE_KEY);
  return stored === "canvas" ? "canvas" : "grid";
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  // Another tab changed the choice.
  const onStorage = (event: StorageEvent) => {
    if (
      event.key === null ||
      event.key === CHIP_GRID_RENDERER_STORAGE_KEY ||
      event.key === LEGACY_QUBIT_RENDERER_STORAGE_KEY
    ) {
      // The other tab's saved choice is the latest one; read it from storage again.
      inMemoryRenderer = null;
      listener();
    }
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

function writeRenderer(renderer: ChipGridRenderer): void {
  inMemoryRenderer = renderer;
  try {
    localStorage.setItem(CHIP_GRID_RENDERER_STORAGE_KEY, renderer);
    if (readStorage(CHIP_GRID_RENDERER_STORAGE_KEY) === renderer) {
      inMemoryRenderer = null;
      // The shared key now decides; drop the legacy one so it cannot disagree. Until the shared
      // key is saved, the legacy one stays as the last saved preference.
      localStorage.removeItem(LEGACY_QUBIT_RENDERER_STORAGE_KEY);
    }
  } catch (error) {
    console.warn("Failed to save to localStorage:", CHIP_GRID_RENDERER_STORAGE_KEY, error);
  }
  listeners.forEach((listener) => listener());
}

/**
 * The chip grid renderer this browser uses on the Metrics and Chip pages, for qubits and
 * couplings alike: the DOM grid by default, or the Canvas (Beta) viewer. Every mounted switch
 * follows a change at once, so switching back to Grid reverts everywhere.
 */
export function useChipGridRenderer(): [ChipGridRenderer, (renderer: ChipGridRenderer) => void] {
  const renderer = useSyncExternalStore(subscribe, readRenderer, (): ChipGridRenderer => "grid");
  const setRenderer = useCallback((next: ChipGridRenderer) => writeRenderer(next), []);
  return [renderer, setRenderer];
}
