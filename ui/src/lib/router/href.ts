import { parseSearch } from "@/lib/router/search";
import type { RouterSearch } from "@/lib/router/search";

/** Router link options for an href string. */
export interface HrefLocation {
  to: string;
  search?: RouterSearch | true;
  hash?: string;
}

const URL_SCHEME = /^[a-z][a-z\d+.-]*:/i;

/**
 * Split an href built at run time (`/execution/c1/e1?view=dag#log`) into the path, search
 * params and hash the router links with. An external URL (`https://…`, `mailto:…`) is kept
 * whole, so the router renders it as a plain external link.
 */
export function hrefLocation(href: string): HrefLocation {
  if (URL_SCHEME.test(href) || href.startsWith("//")) return { to: href };
  // A bare `#id` stays on the current page and keeps its query string.
  if (href.startsWith("#")) return { to: ".", search: true, hash: href.slice(1) };
  const base = typeof window === "undefined" ? "http://localhost/" : window.location.href;
  const url = new URL(href, base);
  return {
    // A literal `$` would read as a route parameter.
    to: url.pathname.replace(/\$/g, "%24"),
    search: parseSearch(url.search),
    hash: url.hash ? url.hash.slice(1) : undefined,
  };
}
