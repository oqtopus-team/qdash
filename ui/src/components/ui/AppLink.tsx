import { Link } from "@tanstack/react-router";
import type { LinkComponentProps } from "@tanstack/react-router";

import { hrefLocation } from "@/lib/router/href";

type AppLinkProps = Omit<
  LinkComponentProps<"a">,
  "to" | "search" | "hash" | "params" | "href" | "activeProps" | "activeOptions"
> & {
  /** An app URL with optional query and hash (`/chip?tab=qubits`), or an external URL. */
  href: string;
};

// The app styles its own current-page links, so the router adds no `active` class; it marks
// a link `aria-current="page"` only when it points at exactly the current URL.
const NO_ACTIVE_PROPS = {};
const EXACT_MATCH = { exact: true } as const;

/**
 * A client-side link to an href built at run time, such as `executionDetailHref(...)`. It
 * preloads the target route on intent like the router's `Link`.
 */
export function AppLink({ href, ...props }: AppLinkProps) {
  return (
    <Link
      {...props}
      {...hrefLocation(href)}
      activeProps={NO_ACTIVE_PROPS}
      activeOptions={EXACT_MATCH}
    />
  );
}
