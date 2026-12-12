import { createFileRoute } from "@tanstack/react-router";

import { HomePageContent } from "@/features/home/HomePageContent";
import { prefetchHomePage } from "@/features/home/homeQueries";
import { prefetchLoaderDeps, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/home")({
  loaderDeps: prefetchLoaderDeps,
  loader: ({ context, deps }) => startPagePrefetch(context.queryClient, deps, prefetchHomePage),
  component: HomePage,
});

function HomePage() {
  return <HomePageContent />;
}
