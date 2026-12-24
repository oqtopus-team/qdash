import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { RuntimeConfigProvider } from "@/contexts/RuntimeConfigContext";
import { ThemeProvider, useTheme } from "@/contexts/ThemeContext";

vi.mock("theme-change", () => ({
  themeChange: vi.fn(),
}));

const RUNTIME_CONFIG = { env: "", defaultTheme: "dark", apiUrl: "/api", timezone: "Asia/Tokyo" };

function ThemeValue() {
  const { theme } = useTheme();
  return <span>{theme}</span>;
}

describe("ThemeProvider", () => {
  afterEach(() => {
    cleanup();
    localStorage.clear();
    document.documentElement.removeAttribute("data-theme");
    vi.unstubAllEnvs();
  });

  it("uses VITE_DEFAULT_THEME when no preference is saved", async () => {
    vi.stubEnv("VITE_DEFAULT_THEME", "dark");

    render(
      <ThemeProvider>
        <ThemeValue />
      </ThemeProvider>,
    );

    await waitFor(() => expect(screen.getByText("dark")).toBeTruthy());
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  });

  it("prefers a saved theme over the configured default", async () => {
    vi.stubEnv("VITE_DEFAULT_THEME", "light");
    localStorage.setItem("theme", "synthwave");

    render(
      <ThemeProvider>
        <ThemeValue />
      </ThemeProvider>,
    );

    await waitFor(() => expect(screen.getByText("synthwave")).toBeTruthy());
    expect(document.documentElement.getAttribute("data-theme")).toBe("synthwave");
    expect(localStorage.getItem("theme")).toBe("synthwave");
  });

  it("falls back to light when the configured default is invalid", async () => {
    vi.stubEnv("VITE_DEFAULT_THEME", "unknown");

    render(
      <ThemeProvider>
        <ThemeValue />
      </ThemeProvider>,
    );

    await waitFor(() => expect(screen.getByText("light")).toBeTruthy());
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  });

  it("uses the runtime DEFAULT_THEME over the build-time default", async () => {
    vi.stubEnv("VITE_DEFAULT_THEME", "light");

    render(
      <RuntimeConfigProvider value={RUNTIME_CONFIG}>
        <ThemeProvider>
          <ThemeValue />
        </ThemeProvider>
      </RuntimeConfigProvider>,
    );

    await waitFor(() => expect(screen.getByText("dark")).toBeTruthy());
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  });

  it("prefers a saved theme over the runtime default", async () => {
    localStorage.setItem("theme", "synthwave");

    render(
      <RuntimeConfigProvider value={RUNTIME_CONFIG}>
        <ThemeProvider>
          <ThemeValue />
        </ThemeProvider>
      </RuntimeConfigProvider>,
    );

    await waitFor(() => expect(screen.getByText("synthwave")).toBeTruthy());
  });

  it("renders the saved theme from the first render, never the default first", () => {
    vi.stubEnv("VITE_DEFAULT_THEME", "light");
    localStorage.setItem("theme", "dracula");
    const rendered: string[] = [];
    function RecordTheme() {
      rendered.push(useTheme().theme);
      return null;
    }

    render(
      <ThemeProvider>
        <RecordTheme />
      </ThemeProvider>,
    );

    // Set before paint, without waiting for a passive effect.
    expect(document.documentElement.getAttribute("data-theme")).toBe("dracula");
    expect(new Set(rendered)).toEqual(new Set(["dracula"]));
  });

  it("replaces an unknown saved theme with the default", async () => {
    vi.stubEnv("VITE_DEFAULT_THEME", "dark");
    localStorage.setItem("theme", "retired-theme");

    render(
      <ThemeProvider>
        <ThemeValue />
      </ThemeProvider>,
    );

    expect(screen.getByText("dark")).toBeTruthy();
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    await waitFor(() => expect(localStorage.getItem("theme")).toBe("dark"));
  });

  it("keeps the saved theme and the document in step when the theme changes", () => {
    localStorage.setItem("theme", "nord");
    let change: (theme: "coffee") => void = () => {};
    function Changer() {
      const { theme, setTheme } = useTheme();
      change = setTheme;
      return <span>{theme}</span>;
    }

    render(
      <ThemeProvider>
        <Changer />
      </ThemeProvider>,
    );
    act(() => change("coffee"));

    expect(screen.getByText("coffee")).toBeTruthy();
    expect(document.documentElement.getAttribute("data-theme")).toBe("coffee");
    expect(localStorage.getItem("theme")).toBe("coffee");
  });
});
