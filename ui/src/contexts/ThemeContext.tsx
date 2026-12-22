import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useState,
} from "react";

import { themeChange } from "theme-change";
import { AVAILABLE_THEMES, DARK_THEMES, type ThemeName } from "@/constants/themes";
import { useRuntimeConfig } from "@/contexts/RuntimeConfigContext";

type Theme = ThemeName;

interface ThemeContextProps {
  theme: Theme;
  setTheme: (theme: Theme) => void;
}

const ThemeContext = createContext<ThemeContextProps | undefined>(undefined);

function parseTheme(value: string | null | undefined): Theme | null {
  return AVAILABLE_THEMES.includes(value as Theme) ? (value as Theme) : null;
}

function readSavedTheme(): string | null {
  return localStorage.getItem("theme");
}

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const defaultTheme = parseTheme(useRuntimeConfig().defaultTheme) ?? "light";
  // Resolved during the first render, the way the pre-paint script in index.html resolves it,
  // so no render or paint ever shows the default theme before the saved one.
  const [theme, setThemeState] = useState<Theme>(
    () => parseTheme(readSavedTheme()) ?? defaultTheme,
  );

  // Before paint, so a document the pre-paint script could not settle is fixed unseen.
  useLayoutEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
  }, [theme]);

  // The default is fixed for the page's lifetime, so this runs once on mount.
  useEffect(() => {
    const savedTheme = readSavedTheme();
    if (savedTheme && parseTheme(savedTheme) === null) {
      localStorage.setItem("theme", defaultTheme);
    }
    themeChange(false);
  }, [defaultTheme]);

  const setTheme = useCallback((newTheme: Theme) => {
    setThemeState(newTheme);
    localStorage.setItem("theme", newTheme);
    document.documentElement.setAttribute("data-theme", newTheme);
  }, []);

  const value = useMemo(
    () => ({
      theme,
      setTheme,
    }),
    [theme, setTheme],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme() {
  const context = useContext(ThemeContext);
  if (!context) {
    throw new Error("useTheme must be used within a ThemeProvider");
  }
  return context;
}

/** True when the active theme has dark surfaces; "light" outside a ThemeProvider. */
export function useIsDarkTheme(): boolean {
  const context = useContext(ThemeContext);
  return DARK_THEMES.includes(context?.theme ?? "light");
}
