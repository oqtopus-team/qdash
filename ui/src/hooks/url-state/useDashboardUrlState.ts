import { useCallback } from "react";

import { useNavigate, useSearch } from "@tanstack/react-router";
import { z } from "zod";

/** A dashboard page's URL has no default values to leave out. */
export const DASHBOARD_SEARCH_DEFAULTS = {} as const;

/** `?chip=` shows a dashboard on another chip than its default, for this view only. */
export const dashboardSearchSchema = z.object({
  chip: z.string().optional().catch(undefined),
});

const DASHBOARD_ROUTE_ID = "/_auth/dashboards/$dashboardId";

/**
 * The chip a dashboard page shows instead of the dashboard's default chip, kept in the URL so
 * reload and a shared link restore it. A change replaces the current history entry, as it did
 * under `nuqs`. The new dashboard page renders the same content without a stored dashboard;
 * there no chip is read, and the chip is part of the draft instead.
 */
export function useDashboardUrlState(): {
  /** The chip in the URL, or `null` for the dashboard's default chip. */
  chipParam: string | null;
  setChipParam: (chip: string | null) => void;
} {
  const search = useSearch({ from: DASHBOARD_ROUTE_ID, shouldThrow: false });
  const navigate = useNavigate({ from: "/dashboards/$dashboardId" });

  const setChipParam = useCallback(
    (next: string | null) => {
      void navigate({
        search: (prev) => ({ ...prev, chip: next || undefined }),
        replace: true,
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  return { chipParam: search?.chip ?? null, setChipParam };
}
