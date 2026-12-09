import { createFileRoute } from "@tanstack/react-router";

import { HomePageContent } from "@/components/features/home/HomePageContent";

export const Route = createFileRoute("/_auth/home")({
  component: HomePage,
});

function HomePage() {
  return <HomePageContent />;
}
