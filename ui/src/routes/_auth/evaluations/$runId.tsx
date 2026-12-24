import { createFileRoute } from "@tanstack/react-router";

import { EvaluationRunDetailPageContent } from "@/features/evaluations/EvaluationRunDetailPageContent";
import { prefetchEvaluationRunDetailPage } from "@/features/evaluations/evaluationsPrefetch";
import { prefetchLoaderDepsOn, startPagePrefetch } from "@/lib/router/prefetch";

export const Route = createFileRoute("/_auth/evaluations/$runId")({
  loaderDeps: prefetchLoaderDepsOn(),
  loader: ({ context, deps, params }) =>
    startPagePrefetch(context.queryClient, deps, (request) =>
      prefetchEvaluationRunDetailPage(request, params.runId),
    ),
  component: EvaluationRunPage,
});

function EvaluationRunPage() {
  const params = Route.useParams();
  return <EvaluationRunDetailPageContent runId={params.runId} />;
}
