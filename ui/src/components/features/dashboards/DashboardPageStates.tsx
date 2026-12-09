import { AppLink } from "@/components/ui/AppLink";

import { ArrowLeft, Bot, Plus } from "lucide-react";

import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorCard } from "@/components/ui/ErrorCard";
import { PageContainer } from "@/components/ui/PageContainer";
import { getApiErrorMessage } from "@/lib/utils/apiError";

export function NotFoundState() {
  return (
    <PageContainer maxWidth>
      <ErrorCard
        title="Dashboard not found"
        message="It was deleted, or its owner has not shared it with the project."
      />
      <div className="mt-4 flex justify-center">
        <AppLink href="/dashboards" className="btn btn-sm">
          <ArrowLeft data-icon="inline-start" aria-hidden="true" />
          All dashboards
        </AppLink>
      </div>
    </PageContainer>
  );
}

export function DashboardSkeleton() {
  return (
    <PageContainer maxWidth>
      <div className="flex flex-col gap-4" aria-busy="true" aria-label="Loading dashboard">
        <div className="skeleton h-8 w-64" />
        <div className="skeleton h-4 w-96 max-w-full" />
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <div className="skeleton h-72" />
          <div className="skeleton h-72" />
        </div>
      </div>
    </PageContainer>
  );
}

export function CannotCreateState() {
  return (
    <PageContainer maxWidth>
      <ErrorCard
        title="You cannot create dashboards"
        message="Your role in this project can view dashboards but not create them."
      />
    </PageContainer>
  );
}

export function LoadFailedState({
  error,
  onRetry,
  retrying,
}: {
  error: unknown;
  onRetry: () => void;
  retrying: boolean;
}) {
  return (
    <PageContainer maxWidth>
      <ErrorCard
        title="Failed to load the dashboard"
        message={getApiErrorMessage(error, "The dashboard could not be loaded")}
        onRetry={onRetry}
        retrying={retrying}
      />
    </PageContainer>
  );
}

/** A dashboard without panels: who can add them and how. */
export function DashboardEmptyState({
  isNew,
  mayEdit,
  openAgent,
  onAddPanel,
}: {
  isNew: boolean;
  mayEdit: boolean;
  openAgent: (() => void) | null;
  onAddPanel: () => void;
}) {
  return (
    <EmptyState
      emoji="chart"
      title={isNew ? "Describe the dashboard you need" : "This dashboard has no panels"}
      description={
        !mayEdit
          ? "Its owner has not added any panels yet"
          : openAgent
            ? "Ask the Agent for maps, tables or notes. You review its draft here before saving."
            : "Add metric heatmaps, metric script results or Markdown notes"
      }
      action={
        mayEdit ? (
          <div className="flex flex-wrap justify-center gap-2">
            {openAgent && (
              <button type="button" className="btn btn-primary btn-sm" onClick={openAgent}>
                <Bot data-icon="inline-start" aria-hidden="true" />
                Ask Agent
              </button>
            )}
            <button type="button" className="btn btn-sm" onClick={onAddPanel}>
              <Plus data-icon="inline-start" aria-hidden="true" />
              Add panel
            </button>
          </div>
        ) : undefined
      }
    />
  );
}
