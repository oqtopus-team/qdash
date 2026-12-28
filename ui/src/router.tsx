import { QueryClient } from "@tanstack/react-query";
import { createHashHistory, createRouter } from "@tanstack/react-router";

import { RouteErrorPage } from "@/components/layout/RouteErrorPage";
import { IS_DEMO_MODE } from "@/lib/demo/demoMode";
import { parseSearch, stringifySearch } from "@/lib/router/search";
import { routeTree } from "@/routeTree.gen";

// Short-lived cache: pages revisited and window refocus within 15 s reuse the data
// already loaded; after that, refocus refreshes it.
export const queryClient = new QueryClient({
  defaultOptions: {
    // A demo snapshot never changes, and a request it lacks fails the same way every time.
    queries: IS_DEMO_MODE ? { staleTime: Infinity, retry: false } : { staleTime: 15_000 },
  },
});

/**
 * The demo is a set of static files under a subdirectory, so its routes live in the URL's hash and
 * a reload always finds `index.html`. The hash history reads a query string before the hash as
 * part of the route's search params, so one added by a referring site is dropped first.
 */
function createDemoHistory() {
  if (window.location.search) {
    window.history.replaceState(null, "", `${window.location.pathname}${window.location.hash}`);
  }
  return createHashHistory();
}

export const router = createRouter({
  routeTree,
  history: IS_DEMO_MODE ? createDemoHistory() : undefined,
  context: { queryClient },
  defaultPreload: "intent",
  // A page that throws renders the error page inside the app chrome.
  defaultErrorComponent: RouteErrorPage,
  parseSearch,
  stringifySearch,
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
