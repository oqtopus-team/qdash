import { createFileRoute, stripSearchParams } from "@tanstack/react-router";

import { NewFlowPageContent } from "@/features/workflow/NewFlowPageContent";
import {
  NEW_FLOW_SEARCH_DEFAULTS,
  newFlowSearchSchema,
} from "@/hooks/url-state/useNewFlowUrlState";

export const Route = createFileRoute("/_auth/workflow/new")({
  validateSearch: newFlowSearchSchema,
  search: { middlewares: [stripSearchParams(NEW_FLOW_SEARCH_DEFAULTS)] },
  component: NewFlowPage,
});

function NewFlowPage() {
  return <NewFlowPageContent />;
}
