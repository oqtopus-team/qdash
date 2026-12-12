import type { Monaco } from "@monaco-editor/react";

// Font-family strings for libraries that render outside the CSS cascade
// (Monaco measures glyphs itself; Plotly writes font names into SVG).
const SANS_FONT = '"Geist Variable"';
const MONO_FONT = '"Geist Mono Variable"';

export const sansFontFamily = `${SANS_FONT}, ui-sans-serif, system-ui, sans-serif`;
export const monoFontFamily = `${MONO_FONT}, ui-monospace, SFMono-Regular, Menlo, monospace`;

/**
 * Monaco measures glyph widths when an editor mounts. A self-hosted font can still be loading at
 * that moment, so the editor keeps fallback metrics and the caret drifts. Call this from onMount.
 */
export function remeasureMonacoFontsWhenLoaded(monaco: Pick<Monaco, "editor">): void {
  if (typeof document === "undefined" || !("fonts" in document)) return;
  const remeasure = () => monaco.editor.remeasureFonts();
  void document.fonts.load(`14px ${MONO_FONT}`).then(remeasure, remeasure);
}
