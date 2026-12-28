// @vitest-environment happy-dom
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import {
  CHIP_GRID_RENDERER_STORAGE_KEY,
  LEGACY_QUBIT_RENDERER_STORAGE_KEY,
  useChipGridRenderer,
} from "../useChipGridRenderer";

function quotaError() {
  return new DOMException("The quota has been exceeded.", "QuotaExceededError");
}

describe("useChipGridRenderer", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.spyOn(console, "warn").mockImplementation(() => {});
  });

  afterEach(() => {
    vi.restoreAllMocks();
    // A successful write hands the choice back to storage for the next test.
    const { result } = renderHook(() => useChipGridRenderer());
    act(() => result.current[1]("grid"));
    localStorage.clear();
  });

  it("defaults to Canvas and uses Grid only when storage holds it", () => {
    const { result, rerender } = renderHook(() => useChipGridRenderer());
    expect(result.current[0]).toBe("canvas");

    localStorage.setItem(LEGACY_QUBIT_RENDERER_STORAGE_KEY, "grid");
    rerender();
    expect(result.current[0]).toBe("grid");

    // The shared key wins, and an unknown value means the default.
    localStorage.setItem(CHIP_GRID_RENDERER_STORAGE_KEY, "unknown");
    rerender();
    expect(result.current[0]).toBe("canvas");
  });

  it("switches back to Grid from a legacy Canvas choice when storage refuses every write", () => {
    localStorage.setItem(LEGACY_QUBIT_RENDERER_STORAGE_KEY, "canvas");
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw quotaError();
    });
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {
      throw quotaError();
    });
    const { result } = renderHook(() => useChipGridRenderer());
    expect(result.current[0]).toBe("canvas");

    act(() => result.current[1]("grid"));
    expect(result.current[0]).toBe("grid");
    expect(localStorage.getItem(LEGACY_QUBIT_RENDERER_STORAGE_KEY)).toBe("canvas");

    act(() => result.current[1]("canvas"));
    expect(result.current[0]).toBe("canvas");
  });

  it("keeps every mounted switch on the in-memory choice when only the save fails", () => {
    localStorage.setItem(LEGACY_QUBIT_RENDERER_STORAGE_KEY, "canvas");
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw quotaError();
    });
    const first = renderHook(() => useChipGridRenderer());
    const second = renderHook(() => useChipGridRenderer());

    act(() => first.result.current[1]("grid"));

    expect(first.result.current[0]).toBe("grid");
    expect(second.result.current[0]).toBe("grid");
    expect(localStorage.getItem(CHIP_GRID_RENDERER_STORAGE_KEY)).toBeNull();
    // The last saved preference survives the failed save.
    expect(localStorage.getItem(LEGACY_QUBIT_RENDERER_STORAGE_KEY)).toBe("canvas");
  });

  it("drops the legacy preference once the shared key is saved", () => {
    localStorage.setItem(LEGACY_QUBIT_RENDERER_STORAGE_KEY, "canvas");
    const { result } = renderHook(() => useChipGridRenderer());

    act(() => result.current[1]("grid"));

    expect(localStorage.getItem(CHIP_GRID_RENDERER_STORAGE_KEY)).toBe("grid");
    expect(localStorage.getItem(LEGACY_QUBIT_RENDERER_STORAGE_KEY)).toBeNull();
  });

  it("follows another tab's saved choice after a failed write", () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw quotaError();
    });
    const { result } = renderHook(() => useChipGridRenderer());
    act(() => result.current[1]("grid"));
    expect(result.current[0]).toBe("grid");

    setItem.mockRestore();
    localStorage.setItem(CHIP_GRID_RENDERER_STORAGE_KEY, "canvas");
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: CHIP_GRID_RENDERER_STORAGE_KEY }));
    });
    expect(result.current[0]).toBe("canvas");
  });
});
