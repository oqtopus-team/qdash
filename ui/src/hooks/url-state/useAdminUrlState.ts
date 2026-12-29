import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import { GetAdminMcpUsageSummarySortBy, GetAdminMcpUsageSummarySource } from "@/schemas";

export const ADMIN_SEARCH_DEFAULTS = {
  tab: "users",
  q: "",
  role: "all",
  defaultProject: "all",
  projectId: "",
  range: "7d",
  source: "all",
  sortBy: "errors",
} as const;

const defaults = ADMIN_SEARCH_DEFAULTS;

export const adminSearchSchema = z.object({
  tab: z.enum(["users", "projects", "system", "plugins", "mcp-usage"]).catch(defaults.tab),
  q: z.string().catch(defaults.q),
  role: z.enum(["all", "admin", "user"]).catch(defaults.role),
  defaultProject: z.enum(["all", "with", "without"]).catch(defaults.defaultProject),
  // The usage filter is independent of the app's active project (project).
  projectId: z.string().trim().catch(defaults.projectId),
  range: z.enum(["24h", "7d", "30d", "90d"]).catch(defaults.range),
  source: z.enum(GetAdminMcpUsageSummarySource).catch(defaults.source),
  sortBy: z.enum(GetAdminMcpUsageSummarySortBy).catch(defaults.sortBy),
  // Match the timeseries API, including its bucket for refused calls.
  tool: z
    .string()
    .regex(/^(?:qdash_[a-z][a-z0-9_]{0,57}|\(refused\))$/)
    .optional()
    .catch(undefined),
});

type AdminSearch = z.output<typeof adminSearchSchema>;
const adminRoute = getRouteApi("/_auth/admin");

export function useAdminUrlState() {
  const search = adminRoute.useSearch();
  const navigate = adminRoute.useNavigate();
  const update = useCallback(
    (changes: Partial<AdminSearch>) => {
      void navigate({
        search: (prev) => ({ ...prev, ...changes }),
        // Typing in the user search should not add a history entry per keystroke.
        replace: changes.q !== undefined,
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );
  return { search, update };
}
