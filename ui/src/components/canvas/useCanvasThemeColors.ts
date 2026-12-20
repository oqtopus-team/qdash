import { useEffect, useState } from "react";

/** Resolved DaisyUI semantic colors, as CSS color strings a canvas accepts. */
export interface CanvasThemeColors {
  base100: string;
  base200: string;
  base300: string;
  baseContent: string;
  primary: string;
  primaryContent: string;
  secondary: string;
  success: string;
  successContent: string;
  error: string;
  errorContent: string;
  warning: string;
  warningContent: string;
  info: string;
  infoContent: string;
  neutral: string;
  neutralContent: string;
}

const COLOR_VARIABLES: Record<keyof CanvasThemeColors, string> = {
  base100: "--color-base-100",
  base200: "--color-base-200",
  base300: "--color-base-300",
  baseContent: "--color-base-content",
  primary: "--color-primary",
  primaryContent: "--color-primary-content",
  secondary: "--color-secondary",
  success: "--color-success",
  successContent: "--color-success-content",
  error: "--color-error",
  errorContent: "--color-error-content",
  warning: "--color-warning",
  warningContent: "--color-warning-content",
  info: "--color-info",
  infoContent: "--color-info-content",
  neutral: "--color-neutral",
  neutralContent: "--color-neutral-content",
};

// Used before the stylesheet resolves a variable, and in tests where nothing does.
const FALLBACK_COLORS: CanvasThemeColors = {
  base100: "#ffffff",
  base200: "#f2f2f2",
  base300: "#e5e6e6",
  baseContent: "#1f2937",
  primary: "#605dff",
  primaryContent: "#ffffff",
  secondary: "#f43098",
  success: "#00a96e",
  successContent: "#ffffff",
  error: "#ff6266",
  errorContent: "#ffffff",
  warning: "#fcb700",
  warningContent: "#1f2937",
  info: "#00bafe",
  infoContent: "#ffffff",
  neutral: "#09090b",
  neutralContent: "#ffffff",
};

/**
 * Resolve each variable through a probe element's computed `color`, so the canvas gets the
 * theme's actual value (for example `oklch(...)`) rather than the variable reference.
 */
function readThemeColors(): CanvasThemeColors {
  if (typeof document === "undefined" || !document.body) return FALLBACK_COLORS;
  const probe = document.createElement("span");
  probe.setAttribute("aria-hidden", "true");
  probe.style.display = "none";
  document.body.append(probe);
  const colors = { ...FALLBACK_COLORS };
  for (const [name, variable] of Object.entries(COLOR_VARIABLES) as [
    keyof CanvasThemeColors,
    string,
  ][]) {
    probe.style.color = "";
    probe.style.color = `var(${variable})`;
    const resolved = getComputedStyle(probe).color;
    if (resolved && !resolved.startsWith("var(")) colors[name] = resolved;
  }
  probe.remove();
  return colors;
}

/**
 * The current theme's semantic colors for canvas drawing. They update when the theme switch
 * changes `data-theme` or `class` on the root element.
 */
export function useCanvasThemeColors(): CanvasThemeColors {
  const [colors, setColors] = useState<CanvasThemeColors>(readThemeColors);

  useEffect(() => {
    const observer = new MutationObserver(() => setColors(readThemeColors()));
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme", "class"],
    });
    return () => observer.disconnect();
  }, []);

  return colors;
}
