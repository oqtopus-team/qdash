import { createFileRoute, stripSearchParams } from "@tanstack/react-router";

import { SettingsPageContent } from "@/features/settings/SettingsPageContent";
import { SETTINGS_SEARCH_DEFAULTS, settingsSearchSchema } from "@/hooks/url-state";

export const Route = createFileRoute("/_auth/settings")({
  validateSearch: settingsSearchSchema,
  search: { middlewares: [stripSearchParams(SETTINGS_SEARCH_DEFAULTS)] },
  component: SettingsPage,
});

function SettingsPage() {
  return <SettingsPageContent />;
}
