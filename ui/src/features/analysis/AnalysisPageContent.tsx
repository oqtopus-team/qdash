"use client";

import { useListChips } from "@/client/chip/chip";
import { CDFView } from "@/features/analysis/CDFView";
import { CorrelationView } from "@/features/analysis/CorrelationView";
import { HistogramView } from "@/features/analysis/HistogramView";
import { TimeSeriesView } from "@/features/analysis/TimeSeriesView";
import { PageContainer } from "@/components/ui/PageContainer";
import { PageHeader } from "@/components/ui/PageHeader";
import { AnalysisPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { ViewSwitch } from "@/components/ui/ViewSwitch";
import { useMetricsConfig } from "@/hooks/useMetricsConfig";
import { useAnalysisUrlState } from "@/hooks/url-state";

export function AnalysisPageContent() {
  const { analysisViewType: currentView, setAnalysisViewType } = useAnalysisUrlState();

  // Check loading state for initial skeleton
  const { isLoading: isChipsLoading } = useListChips();
  const { isLoading: isConfigLoading } = useMetricsConfig();

  // Show skeleton during initial loading
  if (isChipsLoading || isConfigLoading) {
    return <AnalysisPageSkeleton />;
  }

  return (
    <PageContainer maxWidth>
      <div className="space-y-4 sm:space-y-8">
        {/* Header Section */}
        <PageHeader
          title="Analysis"
          description="Time series, histograms, CDFs and correlations of chip parameters"
        />

        <ViewSwitch
          ariaLabel="Analysis view"
          className="overflow-x-auto"
          value={currentView}
          onValueChange={setAnalysisViewType}
          items={[
            { value: "timeseries", label: "Time Series" },
            { value: "histogram", label: "Histogram" },
            { value: "cdf", label: "CDF" },
            { value: "correlation", label: "Correlation" },
          ]}
        />

        {currentView === "timeseries" ? (
          <TimeSeriesView />
        ) : currentView === "histogram" ? (
          <HistogramView />
        ) : currentView === "cdf" ? (
          <CDFView />
        ) : (
          <CorrelationView />
        )}
      </div>
    </PageContainer>
  );
}
