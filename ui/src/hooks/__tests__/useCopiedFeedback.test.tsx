import { StrictMode } from "react";

import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { useCopiedFeedback } from "@/hooks/useCopiedFeedback";

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("useCopiedFeedback", () => {
  it("restarts the reset timer on a repeated copy, also under StrictMode", () => {
    const { result } = renderHook(() => useCopiedFeedback(), { wrapper: StrictMode });

    act(() => result.current.markCopied());
    expect(result.current.copied).toBe(true);
    act(() => vi.advanceTimersByTime(1500));
    act(() => result.current.markCopied());
    act(() => vi.advanceTimersByTime(1999));
    expect(result.current.copied).toBe(true);
    act(() => vi.advanceTimersByTime(1));
    expect(result.current.copied).toBe(false);
  });

  it("clears the flag and its timer when a retry fails", () => {
    const { result } = renderHook(() => useCopiedFeedback());

    act(() => result.current.markCopied());
    act(() => result.current.resetCopied());
    expect(result.current.copied).toBe(false);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("schedules nothing when the copy resolves after unmounting", async () => {
    let resolveCopy = () => {};
    const copy = new Promise<void>((resolve) => {
      resolveCopy = resolve;
    });
    const { result, unmount } = renderHook(() => useCopiedFeedback());
    const settled = copy.then(result.current.markCopied);

    unmount();
    resolveCopy();
    await settled;
    expect(vi.getTimerCount()).toBe(0);
  });
});
