import { useEffect, useState } from "react";

/** How far outside the viewport an element already counts as visible, so it is ready on arrival. */
const PRELOAD_MARGIN = "200px";

const isObservable = () => typeof IntersectionObserver !== "undefined";

/**
 * Whether the element that gets `ref` is in the viewport or close to it, and whether it ever was.
 * Content far down a long page can wait to load, and stop polling once scrolled away. Where the
 * browser cannot tell, the element counts as visible.
 */
export function useElementVisibility<T extends Element>() {
  const [element, ref] = useState<T | null>(null);
  const [visibility, setVisibility] = useState(() => {
    const isVisible = !isObservable();
    return { isVisible, hasBeenVisible: isVisible };
  });

  useEffect(() => {
    if (element === null || !isObservable()) return;
    const observer = new IntersectionObserver(
      (entries) => {
        const isVisible = entries[entries.length - 1].isIntersecting;
        setVisibility(({ hasBeenVisible }) => ({
          isVisible,
          hasBeenVisible: hasBeenVisible || isVisible,
        }));
      },
      { rootMargin: PRELOAD_MARGIN },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [element]);

  return { ref, ...visibility };
}
