import { Component } from "react";
import type { ReactNode } from "react";

import { lazyComponent } from "@/lib/lazyComponent";

// Vite replaces `import.meta.env.DEV` with `false` in production builds, so the dynamic import
// below is dead code there and the devtools packages never reach the bundle.
const LazyDevtoolsPanels = import.meta.env.DEV
  ? lazyComponent<object>(() =>
      import("./TanStackDevtoolsPanels").then((module) => ({
        default: module.TanStackDevtoolsPanels,
      })),
    )
  : null;

// Vitest runs in development mode; tests keep the devtools out of their DOM.
const devtoolsEnabledByDefault = import.meta.env.DEV && !import.meta.env.VITEST;

/** Drops the dock when it fails to load or render, so a devtools error never reaches the app. */
class DevtoolsErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    return this.state.failed ? null : this.props.children;
  }
}

/**
 * Mounts the TanStack Devtools dock (Query, Router, and Pacer panels) on the dev server only.
 * Render it inside both the `QueryClientProvider` and the router.
 */
export function TanStackDevtoolsDock({
  enabled = devtoolsEnabledByDefault,
}: {
  enabled?: boolean;
}) {
  if (!enabled || !LazyDevtoolsPanels) return null;
  return (
    <DevtoolsErrorBoundary>
      <LazyDevtoolsPanels />
    </DevtoolsErrorBoundary>
  );
}
