import { IS_DEMO_MODE } from "@/lib/demo/demoMode";

/** Browser URL of an app path (`/chip?tab=qubits`); the static demo routes in the URL's hash. */
export function appUrl(path: string): string {
  return IS_DEMO_MODE && path.startsWith("/") ? `#${path}` : path;
}

/** Navigates to the given URL with a full page load. */
export function navigateTo(url: string) {
  window.location.assign(appUrl(url));
}

/** The demo's route split into its path, query string and fragment, as they follow the `#`. */
function hashRoute(): { path: string; search: string; fragment: string } {
  const [, path = "/", search = "", fragment = ""] =
    /^#?([^?#]*)(\?[^#]*)?(#.*)?$/.exec(window.location.hash) ?? [];
  return { path: path || "/", search, fragment };
}

/** Query string of the page on screen, with its leading `?` when not empty. */
export function currentSearch(): string {
  return IS_DEMO_MODE ? hashRoute().search : window.location.search;
}

/** URL of the page on screen with another query string, for the History API. */
export function urlWithSearch(params: URLSearchParams): string {
  const query = params.toString();
  const search = query ? `?${query}` : "";
  const { pathname, hash } = window.location;
  if (!IS_DEMO_MODE) return `${pathname}${search}${hash}`;
  const route = hashRoute();
  return `${pathname}#${route.path}${search}${route.fragment}`;
}
