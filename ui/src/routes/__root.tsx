import { Navigate, Outlet, createRootRouteWithContext } from "@tanstack/react-router";
import type { QueryClient } from "@tanstack/react-query";

import { NotFoundPage } from "@/components/layout/NotFoundPage";
import { RouteErrorPage } from "@/components/layout/RouteErrorPage";
import { TopProgressBar } from "@/components/layout/TopProgressBar";
import { getAccessToken } from "@/lib/auth/session";
import { lazyComponent } from "@/lib/lazyComponent";
import { Providers } from "@/providers";

// The app chrome is shared with the code-split `_auth` layout; loading it on demand keeps it,
// and the chat and navigation code it mounts, out of the entry chunk the login page loads.
const AuthenticatedShell = lazyComponent(async () => ({
  default: (await import("@/components/layout/AuthenticatedShell")).AuthenticatedShell,
}));

interface RouterContext {
  queryClient: QueryClient;
}

export const Route = createRootRouteWithContext<RouterContext>()({
  component: RootLayout,
  errorComponent: RouteErrorPage,
  notFoundComponent: RootNotFound,
});

function RootLayout() {
  const { queryClient } = Route.useRouteContext();
  return (
    <Providers queryClient={queryClient}>
      <TopProgressBar />
      <Outlet />
    </Providers>
  );
}

/**
 * An unknown URL is a 404 for a signed-in user, inside the app chrome; anyone else is sent to
 * sign in first. No `_auth` page matched, so the root renders the chrome around the 404 itself.
 */
function RootNotFound() {
  if (!getAccessToken()) return <Navigate to="/login" replace />;
  return (
    <AuthenticatedShell>
      <NotFoundPage />
    </AuthenticatedShell>
  );
}
