import { useCallback } from "react";

import { getRouteApi } from "@tanstack/react-router";
import { z } from "zod";

import { searchFlag } from "@/lib/router/searchSchema";

import { timeRangeSearchShape } from "./timeRangeSearch";
import { SELECTION_MODES } from "./types";

const ANALYSIS_VIEWS = ["timeseries", "histogram", "cdf", "correlation"] as const;
export type AnalysisView = (typeof ANALYSIS_VIEWS)[number];

/**
 * The values the Analysis page URL leaves out: the route strips them from every navigation.
 * `aview` and `parameter` are not among them: the page writes them even at their defaults.
 */
export const ANALYSIS_SEARCH_DEFAULTS = {
  mode: "latest",
  param: "t1",
  errorRate: false,
  xParam: "t1",
  yParam: "t2_echo",
} as const;

/** A threshold read by its leading number, as `nuqs`'s `parseAsFloat` read it. */
const searchThreshold = z
  .union([z.number(), z.string().transform((value) => Number.parseFloat(value))])
  .pipe(z.number());

/**
 * The Analysis page's URL, shared by its four views: the view (`aview`) and chip; the time
 * series' parameter, secondary parameters (`params`) and tag; how each entity's value is picked
 * (`mode`); the histogram's parameter (`param`), error-rate flag and threshold; the correlation's
 * axes; and the `start` and `end` of the time range. A missing, repeated or malformed value
 * reads as its default, or as absent when it has none.
 */
export const analysisSearchSchema = z.object({
  aview: z.enum(ANALYSIS_VIEWS).optional().catch(undefined),
  chip: z.string().optional().catch(undefined),
  parameter: z.string().optional().catch(undefined),
  /** A comma-separated list, as `nuqs`'s `parseAsArrayOf` wrote it; read it with `readParamList`. */
  params: z.string().optional().catch(undefined),
  tag: z.string().optional().catch(undefined),
  mode: z.enum(SELECTION_MODES).catch(ANALYSIS_SEARCH_DEFAULTS.mode),
  param: z.string().catch(ANALYSIS_SEARCH_DEFAULTS.param),
  errorRate: searchFlag,
  threshold: searchThreshold.optional().catch(undefined),
  xParam: z.string().catch(ANALYSIS_SEARCH_DEFAULTS.xParam),
  yParam: z.string().catch(ANALYSIS_SEARCH_DEFAULTS.yParam),
  ...timeRangeSearchShape,
});

type AnalysisSearch = z.output<typeof analysisSearchSchema>;

/** The `params` list, or undefined when the URL has none; an empty value is an empty list. */
export function readParamList(params: string | undefined): string[] | undefined {
  if (params === undefined) return undefined;
  return params === "" ? [] : params.split(",");
}

const analysisRoute = getRouteApi("/_auth/analysis");

/**
 * The Analysis page's search and a function that writes changed fields to it. Each change
 * replaces the current history entry, as it did under `nuqs`.
 */
export function useAnalysisSearch(): {
  search: AnalysisSearch;
  update: (changes: Partial<AnalysisSearch>) => void;
} {
  const search = analysisRoute.useSearch();
  const navigate = analysisRoute.useNavigate();

  const update = useCallback(
    (changes: Partial<AnalysisSearch>) => {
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
