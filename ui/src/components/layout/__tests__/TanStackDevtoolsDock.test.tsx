import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { TanStackDevtoolsDock } from "@/components/layout/TanStackDevtoolsDock";
import { devtoolsPlugins } from "@/components/layout/TanStackDevtoolsPanels";

const dock = vi.hoisted(() => ({ fail: false }));

// Vitest resolves the devtools core to its server build, which cannot mount; a stub stands in
// for the dock so the test covers the guard, the lazy load, and the error boundary.
vi.mock("@/components/layout/TanStackDevtoolsPanels", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/layout/TanStackDevtoolsPanels")>()),
  TanStackDevtoolsPanels: () => {
    if (dock.fail) throw new Error("devtools failed");
    return <div data-testid="tanstack-devtools" />;
  },
}));

afterEach(() => {
  dock.fail = false;
});

describe("TanStackDevtoolsDock", () => {
  it("stays out of the DOM under Vitest by default", () => {
    const { container } = render(<TanStackDevtoolsDock />);
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing when disabled", () => {
    const { container } = render(<TanStackDevtoolsDock enabled={false} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("lazy-loads the devtools dock when enabled", async () => {
    render(<TanStackDevtoolsDock enabled />);
    expect(await screen.findByTestId("tanstack-devtools")).toBeInTheDocument();
  });

  it("renders nothing instead of crashing when the dock throws", async () => {
    // React reports the caught render error on the console.
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    dock.fail = true;
    render(
      <div data-testid="app">
        <TanStackDevtoolsDock enabled />
      </div>,
    );
    await vi.waitFor(() => expect(consoleError).toHaveBeenCalled());
    expect(screen.getByTestId("app")).toBeEmptyDOMElement();
    consoleError.mockRestore();
  });

  it("registers the Query, Router, and Pacer panels", () => {
    expect(devtoolsPlugins.map((plugin) => [plugin.id, plugin.name])).toEqual([
      ["tanstack-query", "TanStack Query"],
      ["tanstack-router", "TanStack Router"],
      ["tanstack-pacer", "TanStack Pacer"],
    ]);
  });
});
