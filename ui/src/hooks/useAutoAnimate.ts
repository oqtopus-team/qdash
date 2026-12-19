import autoAnimate, { type AutoAnimateOptions } from "@formkit/auto-animate";
import { useCallback, type RefCallback } from "react";

export const AUTO_ANIMATE_OPTIONS: Partial<AutoAnimateOptions> = {
  duration: 180,
  easing: "cubic-bezier(0.22, 1, 0.36, 1)",
};

function prefersReducedMotion(): boolean {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches === true;
}

/**
 * Ref callback that animates its element's direct children as they mount, unmount, or move.
 * Use it on short, non-virtualized lists and groups; never on a Plotly or virtualized container.
 * Reduced motion leaves the element untouched.
 */
export function useAutoAnimate<T extends HTMLElement>(): RefCallback<T> {
  return useCallback((node: T | null) => {
    if (!node || prefersReducedMotion()) return;
    const controller = autoAnimate(node, AUTO_ANIMATE_OPTIONS);
    return () => controller.destroy?.();
  }, []);
}
