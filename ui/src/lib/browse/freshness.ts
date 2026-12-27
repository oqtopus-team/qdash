import { IS_DEMO_MODE } from "@/lib/demo/demoMode";

/** How long browsed data counts as fresh, in milliseconds, by how fast it changes. */
export const BROWSE_FRESHNESS = {
  /** A record still in progress. */
  active: 5_000,
  /** A list new records enter as executions run. */
  list: 15_000,
  /** A record that has ended; only a correction or a note changes it. */
  historical: 60_000,
  /** Chips, task catalogs and other settings. */
  config: 300_000,
  /** An image of one version of a figure, which never changes. */
  rendition: Number.POSITIVE_INFINITY,
} as const;

export type BrowseFreshnessTier = keyof typeof BROWSE_FRESHNESS;

/** The stale time of a tier; a demo snapshot never goes stale. */
export function browseStaleTime(tier: BrowseFreshnessTier): number {
  return IS_DEMO_MODE ? Number.POSITIVE_INFINITY : BROWSE_FRESHNESS[tier];
}
