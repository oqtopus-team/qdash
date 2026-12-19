// @vitest-environment happy-dom
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { useDebouncedAutosave } from "@/features/cryo/SaveStatus";

function renderAutosave(save: (value: string) => Promise<void>, initialBaseline = "a") {
  return renderHook(() => useDebouncedAutosave({ initialBaseline, delayMs: 800, save }));
}

describe("useDebouncedAutosave", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("saves only the last value once the debounce window passes", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { result } = renderAutosave(save);

    act(() => {
      result.current.schedule("b");
      result.current.schedule("c");
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(799);
    });
    expect(save).not.toHaveBeenCalled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(save).toHaveBeenCalledOnce();
    expect(save).toHaveBeenCalledWith("c");
    expect(result.current.state).toBe("saved");
    expect(result.current.savedAt).toBeInstanceOf(Date);
  });

  it("saves immediately on flush and cancels the pending timer", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { result } = renderAutosave(save);

    act(() => result.current.schedule("b"));
    await act(() => result.current.flush());
    expect(save).toHaveBeenCalledExactlyOnceWith("b");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(save).toHaveBeenCalledOnce();
  });

  it("skips a save when the value equals the persisted baseline", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { result } = renderAutosave(save);

    act(() => result.current.schedule("a"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(800);
    });
    expect(save).not.toHaveBeenCalled();
    expect(result.current.state).toBe("idle");
  });

  it("treats a saved value as the new baseline", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { result } = renderAutosave(save);

    act(() => result.current.schedule("b"));
    await act(() => result.current.flush());
    act(() => result.current.schedule("b"));
    await act(() => result.current.flush());
    expect(save).toHaveBeenCalledOnce();
  });

  it("reports an error when the save rejects", async () => {
    const save = vi.fn().mockRejectedValue(new Error("offline"));
    const { result } = renderAutosave(save);

    act(() => result.current.schedule("b"));
    await act(() => result.current.flush());
    expect(result.current.state).toBe("error");
  });

  it("saves a pending edit on unmount", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { result, unmount } = renderAutosave(save);

    act(() => result.current.schedule("b"));
    unmount();
    expect(save).toHaveBeenCalledExactlyOnceWith("b");
  });

  it("does nothing on unmount when no edit is pending", () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { unmount } = renderAutosave(save);

    unmount();
    expect(save).not.toHaveBeenCalled();
  });
});
