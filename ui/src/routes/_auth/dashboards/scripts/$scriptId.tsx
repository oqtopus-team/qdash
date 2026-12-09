import { createFileRoute } from "@tanstack/react-router";

import { MetricScriptEditorPageContent } from "@/components/features/metric-scripts/MetricScriptEditorPageContent";

export const Route = createFileRoute("/_auth/dashboards/scripts/$scriptId")({
  component: MetricScriptEditorPage,
});

function MetricScriptEditorPage() {
  const params = Route.useParams();

  return <MetricScriptEditorPageContent scriptId={params.scriptId} />;
}
