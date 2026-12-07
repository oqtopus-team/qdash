"use client";

import { useMemo } from "react";

import {
  useListDashboardTemplates,
  usePreviewDashboardTemplate,
} from "@/client/dashboard/dashboard";

import type { PendingTemplate } from "./DashboardTemplatePreview";
import { sortPanels } from "./layout";

/**
 * The starter template a new, still empty dashboard would copy in on Save, and its preview.
 * `templateId` is null when no template is pending.
 */
export function useTemplatePreview(listEnabled: boolean, templateId: string | null) {
  const templatesQuery = useListDashboardTemplates({
    query: { enabled: listEnabled, staleTime: Infinity },
  });
  const templates = templatesQuery.data?.data?.templates;
  const pendingTemplate: PendingTemplate | null = templateId
    ? (templates?.find((entry) => entry.template_id === templateId) ?? {
        template_id: templateId,
        name: templateId,
        panel_count: null,
      })
    : null;
  // What Save would copy in from the starter template, read without writing anything, so the
  // proposed panels can be reviewed before the dashboard exists.
  const templatePreviewQuery = usePreviewDashboardTemplate(pendingTemplate?.template_id ?? "", {
    query: { enabled: pendingTemplate !== null, staleTime: 60_000, retry: false },
  });
  const templatePreview = pendingTemplate ? templatePreviewQuery.data?.data : undefined;
  const starterScripts = useMemo(
    () =>
      new Map(
        (templatePreview?.scripts_to_create ?? []).map((script) => [script.template_id, script]),
      ),
    [templatePreview],
  );
  const previewPanels = useMemo(() => sortPanels(templatePreview?.panels ?? []), [templatePreview]);

  return { pendingTemplate, templatePreviewQuery, templatePreview, starterScripts, previewPanels };
}
