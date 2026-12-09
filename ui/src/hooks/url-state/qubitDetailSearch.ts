import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import { timeRangeSearchShape } from "./timeRangeSearch";
import { URL_DEFAULTS } from "./types";

const QUBIT_VIEW_MODES = ["dashboard", "history", "timeseries"] as const;
export type QubitViewMode = (typeof QUBIT_VIEW_MODES)[number];

/** The values the qubit detail page URL leaves out: the route strips them from every navigation. */
export const QUBIT_DETAIL_SEARCH_DEFAULTS = {
  task: URL_DEFAULTS.TASK,
  qview: "dashboard",
  param: "t1",
  tag: "daily",
} as const;

/**
 * The qubit detail page's URL: the chip, the task, the view (`qview`), the time-series view's
 * parameter (`param`) and tag, and the `start` and `end` of the time range. A missing or
 * repeated value reads as its default, and an unknown view as the dashboard.
 */
export const qubitDetailSearchSchema = z.object({
  chip: z.string().optional().catch(undefined),
  task: z.string().catch(QUBIT_DETAIL_SEARCH_DEFAULTS.task),
  qview: z.enum(QUBIT_VIEW_MODES).catch(QUBIT_DETAIL_SEARCH_DEFAULTS.qview),
  param: z.string().catch(QUBIT_DETAIL_SEARCH_DEFAULTS.param),
  tag: z.string().catch(QUBIT_DETAIL_SEARCH_DEFAULTS.tag),
  ...timeRangeSearchShape,
});

type QubitDetailSearch = z.output<typeof qubitDetailSearchSchema>;

const qubitDetailRoute = getRouteApi("/_auth/chip/$chipId/qubit/$qubitId");

/**
 * The qubit detail page's search and a function that writes changed fields to it. Each change
 * replaces the current history entry, as it did under `nuqs`.
 */
export function useQubitDetailSearch(): {
  search: QubitDetailSearch;
  update: (changes: Partial<QubitDetailSearch>) => void;
} {
  const search = qubitDetailRoute.useSearch();
  const navigate = qubitDetailRoute.useNavigate();

  const update = useCallback(
    (changes: Partial<QubitDetailSearch>) => {
      void navigate({
        search: (prev) => ({ ...prev, ...changes }),
        replace: true,
        hash: true,
        resetScroll: false,
      });
    },
    [navigate],
  );

  return { search, update };
}
