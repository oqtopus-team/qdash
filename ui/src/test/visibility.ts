import { act } from "@testing-library/react";
import { beforeEach, vi } from "vite-plus/test";

/**
 * Replaces the browser's `IntersectionObserver`, which happy-dom never notifies: every observed
 * element starts in view. The returned function scrolls them all out of view, or back.
 */
export function stubVisibility(): (isIntersecting: boolean) => void {
  const observers = new Set<(isIntersecting: boolean) => void>();
  let isInView = true;

  class FakeIntersectionObserver {
    private readonly notify: (isIntersecting: boolean) => void;

    constructor(callback: (entries: { isIntersecting: boolean }[]) => void) {
      this.notify = (isIntersecting) => callback([{ isIntersecting }]);
    }
    observe() {
      observers.add(this.notify);
      this.notify(isInView);
    }
    disconnect() {
      observers.delete(this.notify);
    }
  }

  beforeEach(() => {
    isInView = true;
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
  });

  return (isIntersecting) => {
    isInView = isIntersecting;
    act(() => observers.forEach((notify) => notify(isIntersecting)));
  };
}
