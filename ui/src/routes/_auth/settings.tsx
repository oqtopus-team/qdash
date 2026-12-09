import { createFileRoute } from "@tanstack/react-router";

import { SettingsPageContent } from "@/features/settings/SettingsPageContent";

export const Route = createFileRoute("/_auth/settings")({
  component: SettingsPage,
});

function SettingsPage() {
  return <SettingsPageContent />;
}
