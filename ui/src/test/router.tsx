import { act, render } from "@testing-library/react";
import type { RenderOptions } from "@testing-library/react";
import {
  RouterContextProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  stripSearchParams,
} from "@tanstack/react-router";
import type { AnyValidator } from "@tanstack/react-router";
import type { ReactElement, ReactNode } from "react";
import { vi } from "vite-plus/test";

import { parseSearch, stringifySearch } from "@/lib/router/search";

/** A router at `url` with no pages of its own, for components that link or read the URL. */
export function createTestRouter(url = "/") {
  return createRouter({
    routeTree: createRootRoute(),
    history: createMemoryHistory({ initialEntries: [url] }),
    parseSearch,
    stringifySearch,
  });
}

interface RenderWithRouterOptions extends Omit<RenderOptions, "queries"> {
  /** The URL the component sees: path, query string and hash. Defaults to "/". */
  url?: string;
}

/**
 * Render `ui` inside a router context at `url`, synchronously like `render`. Navigation is
 * recorded, not performed: assert on the returned `navigate` spy, for example
 * `expect(navigate).toHaveBeenCalledWith(expect.objectContaining({ href: "/chat" }))`.
 * `setUrl` moves the router to another URL, as the browser's back button would.
 */
export function renderWithRouter(
  ui: ReactElement,
  { url = "/", wrapper: Wrapper, ...options }: RenderWithRouterOptions = {},
) {
  const router = createTestRouter(url);
  const navigate = vi.spyOn(router, "navigate").mockResolvedValue(undefined);
  function RouterWrapper({ children }: { children: ReactNode }) {
    return (
      <RouterContextProvider router={router}>
        {Wrapper ? <Wrapper>{children}</Wrapper> : children}
      </RouterContextProvider>
    );
  }
  async function setUrl(nextUrl: string) {
    await act(async () => {
      router.history.push(nextUrl);
      await router.load();
    });
  }
  return { ...render(ui, { ...options, wrapper: RouterWrapper }), router, navigate, setUrl };
}

/** One history change: the query string it moved to, and whether it added an entry. */
export interface UrlUpdate {
  searchStr: string;
  history: "push" | "replace";
}

interface RenderAtRouteOptions extends RenderWithRouterOptions {
  /** The page's path below the `_auth` layout, such as `/inbox`; its route id is `/_auth/inbox`. */
  path: string;
  /** The route's `validateSearch` schema. */
  validateSearch: AnyValidator;
  /** The route's default search values, which `stripSearchParams` leaves out of the URL. */
  searchDefaults: Record<string, unknown>;
}

/**
 * Render `ui` as the page at `path`, with search params validated as the app's route does:
 * the route has `validateSearch` and strips `searchDefaults` from each navigation. Unlike
 * `renderWithRouter`, a navigation that stays on the page really changes the URL, so a hook
 * that reads the route's search sees the result. A navigation to another page is only recorded
 * on the `navigate` spy, as the page has no route to go to. `urlUpdates` lists each history
 * change; `goTo` moves to another URL of the page and `back` goes one entry back.
 */
export async function renderAtRoute(
  ui: ReactElement,
  {
    url = "/",
    path,
    validateSearch,
    searchDefaults,
    wrapper: Wrapper,
    ...options
  }: RenderAtRouteOptions,
) {
  const rootRoute = createRootRoute();
  const authRoute = createRoute({ getParentRoute: () => rootRoute, id: "_auth" });
  const pageRoute = createRoute({
    getParentRoute: () => authRoute,
    path,
    validateSearch,
    search: { middlewares: [stripSearchParams(searchDefaults)] },
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([authRoute.addChildren([pageRoute])]),
    history: createMemoryHistory({ initialEntries: [url] }),
    parseSearch,
    stringifySearch,
  });
  const stayOnPage = router.navigate;
  const navigate = vi.spyOn(router, "navigate").mockImplementation((navigateOptions) => {
    const next = router.buildLocation(navigateOptions);
    if (next.pathname !== router.state.location.pathname) return Promise.resolve();
    return stayOnPage(navigateOptions);
  });
  const urlUpdates: UrlUpdate[] = [];
  // RouterProvider would reload the matches on each history change; `ui` renders without it.
  router.history.subscribe(({ location, action }) => {
    if (action.type === "PUSH" || action.type === "REPLACE") {
      urlUpdates.push({
        searchStr: location.search,
        history: action.type === "PUSH" ? "push" : "replace",
      });
    }
    void router.load();
  });
  await act(() => router.load());

  function RouterWrapper({ children }: { children: ReactNode }) {
    return (
      <RouterContextProvider router={router}>
        {Wrapper ? <Wrapper>{children}</Wrapper> : children}
      </RouterContextProvider>
    );
  }
  /** Move to `nextUrl` as a link outside the router, such as a project switch, would. */
  async function goTo(nextUrl: string, history: "push" | "replace" = "push") {
    await act(async () => {
      router.history[history](nextUrl);
      await router.load();
    });
  }
  async function back() {
    await act(async () => {
      router.history.back();
      await router.load();
    });
  }
  const rendered = render(ui, { ...options, wrapper: RouterWrapper });
  return { ...rendered, router, navigate, urlUpdates, goTo, back };
}
