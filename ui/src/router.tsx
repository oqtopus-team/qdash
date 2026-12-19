import { QueryClient } from "@tanstack/react-query";
import { createRouter } from "@tanstack/react-router";

import { RouteErrorPage } from "@/components/layout/RouteErrorPage";
import { parseSearch, stringifySearch } from "@/lib/router/search";
import { routeTree } from "@/routeTree.gen";

// Short-lived cache: pages revisited and window refocus within 15 s reuse the data
// already loaded; after that, refocus refreshes it.
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: { staleTime: 15_000 },
  },
});

/**
 * Route changes cross-fade through the View Transitions API, tagged with the `page` type that
 * `globals.css` styles. Only a path change animates: search-param updates (filters, URL-bound
 * inputs) and hash changes swap in place, and reduced motion skips the transition entirely.
 * Browsers that cannot scope a transition by type would fade every URL update, so they skip it.
 */
function supportsViewTransitionTypes(): boolean {
  return (
    typeof document !== "undefined" &&
    typeof document.startViewTransition === "function" &&
    typeof CSS !== "undefined" &&
    CSS.supports?.("selector(:active-view-transition-type(page))") === true
  );
}

export const router = createRouter({
  routeTree,
  context: { queryClient },
  defaultPreload: "intent",
  defaultViewTransition: supportsViewTransitionTypes()
    ? {
        types: ({ pathChanged }) =>
          pathChanged && !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
            ? ["page"]
            : false,
      }
    : false,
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
