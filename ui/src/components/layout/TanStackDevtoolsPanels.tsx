import { TanStackDevtools } from "@tanstack/react-devtools";
import type { TanStackDevtoolsReactPlugin } from "@tanstack/react-devtools";
import { pacerDevtoolsPlugin } from "@tanstack/react-pacer-devtools";
import { ReactQueryDevtoolsPanel } from "@tanstack/react-query-devtools";
import { TanStackRouterDevtoolsPanel } from "@tanstack/react-router-devtools";

/**
 * Panels shown in the unified TanStack Devtools dock. Add a TanStack library's panel with one
 * entry here. The array lives at module scope because `TanStackDevtools` re-registers its
 * plugins whenever the array identity changes.
 */
export const devtoolsPlugins: TanStackDevtoolsReactPlugin[] = [
  { id: "tanstack-query", name: "TanStack Query", render: <ReactQueryDevtoolsPanel /> },
  { id: "tanstack-router", name: "TanStack Router", render: <TanStackRouterDevtoolsPanel /> },
  { id: "tanstack-pacer", ...pacerDevtoolsPlugin() },
];

/**
 * The devtools dock itself. Load it only through `TanStackDevtoolsDock`, which keeps these
 * packages out of production bundles. The panels portal into the dock, so they read the query
 * client and router from the surrounding React context.
 */
export function TanStackDevtoolsPanels() {
  return <TanStackDevtools plugins={devtoolsPlugins} />;
}
