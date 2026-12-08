"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties } from "react";

import type {
  Config,
  Layout,
  PlotHoverEvent,
  PlotMouseEvent,
  PlotRelayoutEvent,
  PlotSelectionEvent,
} from "plotly.js";
import Plotly from "plotly.js-dist-min";
import { useIsDarkTheme } from "@/contexts/ThemeContext";
import { chartTheme, themedLayout } from "@/lib/chartTheme";

interface PlotFigure {
  data: Plotly.Data[];
  layout: Partial<Layout>;
  frames: unknown[];
}

interface PlotProps {
  data: Plotly.Data[];
  layout?: Partial<Layout>;
  config?: Partial<Config>;
  style?: CSSProperties;
  className?: string;
  useResizeHandler?: boolean;
  onInitialized?: (figure: PlotFigure, graphDiv: HTMLElement) => void;
  onUpdate?: (figure: PlotFigure, graphDiv: HTMLElement) => void;
  onPurge?: (figure: PlotFigure, graphDiv: HTMLElement) => void;
  onSelected?: (event: PlotSelectionEvent) => void;
  onClick?: (event: PlotMouseEvent) => void;
  onHover?: (event: PlotHoverEvent) => void;
  onUnhover?: (event: PlotHoverEvent) => void;
  onRelayout?: (event: PlotRelayoutEvent) => void;
}

const typedPlotly = Plotly as unknown as {
  Plots: { resize: (div: HTMLElement) => void };
  react: (
    div: HTMLElement,
    data: PlotProps["data"],
    layout?: PlotProps["layout"],
    config?: PlotProps["config"],
  ) => Promise<HTMLElement>;
  purge: (div: HTMLElement) => void;
};

const PLOTLY_EVENTS = [
  ["plotly_selected", "onSelected"],
  ["plotly_click", "onClick"],
  ["plotly_hover", "onHover"],
  ["plotly_unhover", "onUnhover"],
  ["plotly_relayout", "onRelayout"],
] as const;

export default function Plot({
  data,
  layout: layoutProp,
  config,
  style,
  className,
  useResizeHandler = false,
  onInitialized,
  onUpdate,
  onPurge,
  onSelected,
  onClick,
  onHover,
  onUnhover,
  onRelayout,
}: PlotProps) {
  const [renderError, setRenderError] = useState<Error | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const isInitializedRef = useRef(false);
  const isDark = useIsDarkTheme();
  const layout = useMemo<Partial<Layout>>(
    () => themedLayout(layoutProp, chartTheme(isDark)),
    [layoutProp, isDark],
  );

  // Callbacks are read through a ref, so a new handler identity on a parent render does not
  // trigger another Plotly.react call.
  const handlersRef = useRef({
    onInitialized,
    onUpdate,
    onPurge,
    onSelected,
    onClick,
    onHover,
    onUnhover,
    onRelayout,
  });
  const figureRef = useRef<PlotFigure>({ data, layout, frames: [] });
  useEffect(() => {
    handlersRef.current = {
      onInitialized,
      onUpdate,
      onPurge,
      onSelected,
      onClick,
      onHover,
      onUnhover,
      onRelayout,
    };
    figureRef.current = { data, layout, frames: [] };
  });

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    let cancelled = false;

    void typedPlotly
      .react(container, data, layout, config)
      .then((graphDiv) => {
        if (cancelled) return;

        const figure: PlotFigure = { data, layout, frames: [] };
        const handlers = handlersRef.current;

        if (!isInitializedRef.current) {
          isInitializedRef.current = true;
          handlers.onInitialized?.(figure, graphDiv);
        } else {
          handlers.onUpdate?.(figure, graphDiv);
        }

        const emitter = graphDiv as HTMLElement & {
          on?: (event: string, handler: (...args: unknown[]) => void) => void;
          removeAllListeners?: (event?: string) => void;
        };
        for (const [event, key] of PLOTLY_EVENTS) {
          emitter.removeAllListeners?.(event);
          // Dispatch to the latest handler, so a callback replaced after this render still runs.
          emitter.on?.(event, (payload: unknown) => {
            const handler = handlersRef.current[key] as ((event: unknown) => void) | undefined;
            handler?.(payload);
          });
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setRenderError(error instanceof Error ? error : new Error(String(error)));
        }
      });

    return () => {
      cancelled = true;
    };
  }, [config, data, layout]);

  useEffect(() => {
    if (!useResizeHandler) return;

    const container = containerRef.current;
    if (!container) return;

    const resize = () => typedPlotly.Plots.resize(container);
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(resize);
    observer?.observe(container);
    window.addEventListener("resize", resize);

    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", resize);
    };
  }, [useResizeHandler]);

  // Purge only on unmount; prop updates go through Plotly.react in place.
  useEffect(() => {
    const container = containerRef.current;

    return () => {
      if (!container) return;
      handlersRef.current.onPurge?.(figureRef.current, container);
      typedPlotly.purge(container);
    };
  }, []);

  // Surface asynchronous Plotly failures to the enclosing React error boundary.
  if (renderError) throw renderError;

  return <div ref={containerRef} style={style} className={className} />;
}
