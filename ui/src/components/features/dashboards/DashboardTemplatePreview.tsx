"use client";

import type { ReactNode } from "react";

import type { DashboardTemplatePreviewResponse, TemplatePreviewPanel } from "@/schemas";
import { getApiErrorMessage } from "@/lib/utils/apiError";

import { DashboardGrid } from "./DashboardGrid";

export interface PendingTemplate {
  template_id: string;
  name: string;
  panel_count: number | null;
}

interface DashboardTemplatePreviewProps {
  template: PendingTemplate;
  preview: DashboardTemplatePreviewResponse | undefined;
  panels: TemplatePreviewPanel[];
  isLoading: boolean;
  isError: boolean;
  error: unknown;
  renderPanel: (panel: TemplatePreviewPanel) => ReactNode;
}

/** Read-only preview of what Save copies in from a new dashboard's starter template. */
export function DashboardTemplatePreview({
  template,
  preview,
  panels,
  isLoading,
  isError,
  error,
  renderPanel,
}: DashboardTemplatePreviewProps) {
  return (
    <div className="flex flex-col gap-4">
      <div role="status" className="alert alert-soft text-sm">
        <span>
          Preview of the <span className="font-medium">{template.name}</span> template
          {template.panel_count !== null ? ` (${template.panel_count} panels)` : ""}. Nothing is
          created until you save; Save copies these panels into a private dashboard.
          {(preview?.scripts_to_create ?? []).map((script) => (
            <span key={script.template_id}>
              {" "}
              Save also adds the metric script <span className="font-medium">{script.name}</span>,
              shared with the project, which the script panels read; until then they run its starter
              source as an unsaved preview.
            </span>
          ))}
        </span>
      </div>
      {isLoading ? (
        <div
          className="grid grid-cols-1 gap-4 md:grid-cols-2"
          aria-busy="true"
          aria-label="Loading the template preview"
        >
          <div className="skeleton h-72" />
          <div className="skeleton h-72" />
        </div>
      ) : isError ? (
        <div role="alert" className="alert alert-warning alert-soft text-sm">
          {getApiErrorMessage(error, "Failed to load the template preview")}
        </div>
      ) : (
        <DashboardGrid
          data-testid="template-preview-grid"
          panels={panels}
          editable={false}
          renderPanel={renderPanel}
        />
      )}
    </div>
  );
}
