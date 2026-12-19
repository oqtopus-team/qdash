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

export const router = createRouter({
  routeTree,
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
