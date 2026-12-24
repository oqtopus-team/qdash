import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

/** The new flow URL has no default values to leave out. */
export const NEW_FLOW_SEARCH_DEFAULTS = {} as const;

/**
 * The new flow page's URL: the chip the flow runs on (`chip_id`), the backend whose templates
 * are listed, the template a link asks to open first, and the guide that opened the page
 * (`journey`). Every field may be missing.
 */
export const newFlowSearchSchema = z.object({
  chip_id: z.string().optional().catch(undefined),
  backend: z.string().optional().catch(undefined),
  template: z.string().optional().catch(undefined),
  journey: z.string().optional().catch(undefined),
});

interface UseNewFlowUrlStateResult {
  /** The chip in the URL, or an empty string. */
  chipId: string;
  setChipId: (chipId: string) => void;
  backend: string | null;
  setBackend: (backend: string) => void;
  /** The template a link asks to open first. */
  requestedTemplateId: string | null;
  journey: string | null;
}

const newFlowRoute = getRouteApi("/_auth/workflow/new");

/**
 * The new flow page's chip and template backend, kept in the URL so reload and a shared link
 * restore them, with the template and guide a link opened it with. Each change replaces the
 * current history entry, as it did under `nuqs`.
 */
export function useNewFlowUrlState(): UseNewFlowUrlStateResult {
  const { chip_id, backend, template, journey } = newFlowRoute.useSearch();
  const navigate = newFlowRoute.useNavigate();

  const update = useCallback(
    (changes: { chip_id?: string; backend?: string }) => {
      void navigate({
        search: (prev) => ({ ...prev, ...changes }),
        replace: true,
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  const setChipId = useCallback((next: string) => update({ chip_id: next || undefined }), [update]);
  const setBackend = useCallback(
    (next: string) => update({ backend: next || undefined }),
    [update],
  );

  return {
    chipId: chip_id ?? "",
    setChipId,
    backend: backend ?? null,
    setBackend,
    requestedTemplateId: template ?? null,
    journey: journey ?? null,
  };
}
