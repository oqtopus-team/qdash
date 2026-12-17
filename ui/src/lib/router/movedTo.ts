import { redirect } from "@tanstack/react-router";

interface MovedPageContext<P> {
  params: P;
  location: { searchStr: string };
}

/**
 * `beforeLoad` of a page that moved: replaces the URL with the page's new path and keeps the
 * query string, so old links and bookmarks still land on the page.
 */
export function movedTo<P = unknown>(target: string | ((params: P) => string)) {
  return ({ params, location }: MovedPageContext<P>): never => {
    const path = typeof target === "string" ? target : target(params);
    throw redirect({ href: `${path}${location.searchStr}`, replace: true });
  };
}
