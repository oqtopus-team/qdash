import { Navigate, Outlet, createRootRouteWithContext } from "@tanstack/react-router";
import type { QueryClient } from "@tanstack/react-query";

import { AppLayout } from "@/components/layout/AppLayout";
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
      <AppLayout>
        <Outlet />
      </AppLayout>
    </Providers>
  );
}

/** An unknown URL is a 404 for a signed-in user; anyone else is sent to sign in first. */
function RootNotFound() {
  if (!getAccessToken()) return <Navigate to="/login" replace />;
  return <NotFoundPage />;
}
