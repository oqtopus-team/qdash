"use client";

import { useMemo, useState } from "react";

import { isAxiosError } from "axios";

import type { useUpdateDashboard } from "@/client/dashboard/dashboard";
import { useListMetricScripts } from "@/client/metric-script/metric-script";
import type { DashboardPanelResponse, DashboardResponse } from "@/schemas";
import { useToast } from "@/components/ui/Toast";
import { getApiErrorMessage } from "@/lib/utils/apiError";

import { readMetricScriptConfig } from "./panelConfig";

interface DashboardSharingOptions {
  canEdit: boolean;
  dashboard: DashboardResponse | undefined;
  savedPanels: DashboardPanelResponse[];
  storedId: string;
  updateMutation: ReturnType<typeof useUpdateDashboard>;
  storeResponse: (response: DashboardResponse) => void;
}

/** Share or unshare a dashboard, explaining which private scripts block sharing. */
export function useDashboardSharing({
  canEdit,
  dashboard,
  savedPanels,
  storedId,
  updateMutation,
  storeResponse,
}: DashboardSharingOptions) {
  const toast = useToast();
  // Why the dashboard cannot be shared yet: the server's reason, or null when the private
  // scripts below explain it on their own.
  const [sharingBlocked, setSharingBlocked] = useState<{ message: string | null } | null>(null);

  // Scripts the caller can see, to explain sharing limits before the server refuses a save.
  const scriptsQuery = useListMetricScripts({ query: { enabled: canEdit } });
  const scripts = useMemo(() => scriptsQuery.data?.data.scripts ?? [], [scriptsQuery.data]);

  const shared = dashboard?.visibility === "project";

  // Private scripts the saved panels use; a shared dashboard may only show shared scripts.
  // Sharing is never granted here: the owner shares the script from its own settings.
  const privateScripts = scripts.filter(
    (script) =>
      script.visibility === "private" &&
      savedPanels.some(
        (panel) =>
          panel.type === "metric_script" &&
          readMetricScriptConfig(panel).script_id === script.script_id,
      ),
  );

  const toggleSharing = () => {
    if (!dashboard) return;
    if (!shared && privateScripts.length > 0) {
      setSharingBlocked({ message: null });
      return;
    }
    updateMutation.mutate(
      { dashboardId: storedId, data: { visibility: shared ? "private" : "project" } },
      {
        onSuccess: (response) => {
          storeResponse(response.data);
          toast.success(shared ? "Dashboard is now private" : "Dashboard shared with the project");
        },
        onError: (error) => {
          if (!shared && isAxiosError(error) && error.response?.status === 422) {
            setSharingBlocked({ message: getApiErrorMessage(error, "Failed to change sharing") });
            return;
          }
          toast.error(getApiErrorMessage(error, "Failed to change sharing"));
        },
      },
    );
  };

  return {
    shared,
    privateScripts,
    sharingBlocked,
    closeSharingBlocked: () => setSharingBlocked(null),
    toggleSharing,
  };
}
