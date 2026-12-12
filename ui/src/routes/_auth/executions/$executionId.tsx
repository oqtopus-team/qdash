import { useEffect } from "react";

import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { Loader2 } from "lucide-react";

import { useGetExecution } from "@/client/execution/execution";
import { EXECUTION_DETAIL_SEARCH_DEFAULTS } from "@/hooks/url-state/useExecutionDetailUrlState";

export const Route = createFileRoute("/_auth/executions/$executionId")({
  component: ExecutionRedirectPage,
});

/**
 * `/executions/{id}` has no page of its own: the execution page lives under
 * its chip. Links built from an execution id alone (pi-qdash, the API's
 * dispatch responses) land here and are sent on to the real page.
 */
function ExecutionRedirectPage() {
  const { executionId } = Route.useParams();
  const navigate = useNavigate();
  const { data, isError } = useGetExecution(executionId, { query: { retry: false } });
  const chipId = data?.data?.chip_id;

  useEffect(() => {
    if (chipId) {
      void navigate({
        to: "/execution/$chipId/$executionId",
        params: { chipId, executionId },
        // A link from an execution id alone was opened from no Executions list view.
        search: EXECUTION_DETAIL_SEARCH_DEFAULTS,
        replace: true,
      });
    }
  }, [chipId, executionId, navigate]);

  if (isError || (data && !chipId)) {
    return (
      <div className="p-8 text-sm text-base-content/60">
        Execution {executionId} was not found in this project.
      </div>
    );
  }
  return (
    <div className="flex items-center gap-2 p-8 text-sm text-base-content/60">
      <Loader2 className="w-4 h-4 animate-spin" /> Opening execution {executionId}…
    </div>
  );
}
