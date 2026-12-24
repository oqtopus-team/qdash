import { Suspense, lazy } from "react";
import type { ComponentType, ReactNode } from "react";

/**
 * Wraps a code-split component in `React.lazy` and `<Suspense>`, showing `fallback` while
 * its module loads.
 */
export function lazyComponent<P extends object>(
  load: () => Promise<{ default: ComponentType<P> }>,
  fallback: ReactNode = null,
): ComponentType<P> {
  const Lazy = lazy(load);

  function LazyComponent(props: P) {
    return (
      <Suspense fallback={fallback}>
        <Lazy {...props} />
      </Suspense>
    );
  }

  return LazyComponent;
}
