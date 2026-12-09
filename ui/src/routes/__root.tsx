import { Navigate, Outlet, createRootRouteWithContext } from "@tanstack/react-router";
import type { QueryClient } from "@tanstack/react-query";

import { AuthenticatedShell } from "@/components/layout/AuthenticatedShell";
import { NotFoundPage } from "@/components/layout/NotFoundPage";
import { RouteErrorPage } from "@/components/layout/RouteErrorPage";
import { TopProgressBar } from "@/components/layout/TopProgressBar";
import { getAccessToken } from "@/lib/auth/session";
import { Providers } from "@/providers";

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
