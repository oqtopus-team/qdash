import { act, render } from "@testing-library/react";
import type { RenderOptions } from "@testing-library/react";
import {
  RouterContextProvider,
  createMemoryHistory,
  createRootRoute,
  createRouter,
} from "@tanstack/react-router";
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
