import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

/** The tabs of the Dashboards page: the user's dashboards, or the metric scripts they use. */
export const DASHBOARD_LIST_TABS = ["dashboards", "scripts"] as const;
export type DashboardListTab = (typeof DASHBOARD_LIST_TABS)[number];

/** The values the Dashboards URL leaves out: the route strips them from every navigation. */
export const DASHBOARD_LIST_SEARCH_DEFAULTS = { tab: "dashboards" } as const;

/** `?tab=scripts` opens the scripts tab; a missing or unknown value opens the dashboards. */
export const dashboardListSearchSchema = z.object({
  tab: z.enum(DASHBOARD_LIST_TABS).catch(DASHBOARD_LIST_SEARCH_DEFAULTS.tab),
});

const dashboardListRoute = getRouteApi("/_auth/dashboards/");

/**
 * The open tab of the Dashboards page, kept in the URL so reload and a shared link restore it.
 * A switch replaces the current history entry, as it did under `nuqs`.
 */
export function useDashboardListUrlState(): {
  tab: DashboardListTab;
  setTab: (tab: DashboardListTab) => void;
} {
  const { tab } = dashboardListRoute.useSearch();
  const navigate = dashboardListRoute.useNavigate();

  const setTab = useCallback(
    (next: DashboardListTab) => {
      void navigate({
        search: (prev) => ({ ...prev, tab: next }),
        replace: true,
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  return { tab, setTab };
}
