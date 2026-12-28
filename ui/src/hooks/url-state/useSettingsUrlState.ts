import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

const SETTINGS_TABS = ["appearance", "project", "agent", "integrations", "account", "api"] as const;
type SettingsTab = (typeof SETTINGS_TABS)[number];

/** The values the Settings URL leaves out: the route strips them from every navigation. */
export const SETTINGS_SEARCH_DEFAULTS = { tab: "appearance" } as const;

/** `?tab=project` opens a tab directly; a missing or unknown tab reads as Appearance. */
export const settingsSearchSchema = z.object({
  tab: z.enum(SETTINGS_TABS).catch(SETTINGS_SEARCH_DEFAULTS.tab),
});

const settingsRoute = getRouteApi("/_auth/settings");

/**
 * The open Settings tab, kept in the URL so a link such as `/settings?tab=project` opens it even
 * when Settings is already showing another tab.
 */
export function useSettingsUrlState(): {
  tab: SettingsTab;
  setTab: (tab: SettingsTab, options?: { replace?: boolean }) => void;
} {
  const { tab } = settingsRoute.useSearch();
  const navigate = settingsRoute.useNavigate();

  const setTab = useCallback(
    (next: SettingsTab, options: { replace?: boolean } = {}) => {
      void navigate({
        search: (prev) => ({ ...prev, tab: next }),
        replace: options.replace,
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  return { tab, setTab };
}
