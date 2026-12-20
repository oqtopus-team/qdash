import { useId, useState, type FormEvent, type ReactNode } from "react";

import { Maximize, Minimize, Minus, Plus, Scan, Search } from "lucide-react";

interface ChipCanvasToolbarProps {
  zoomPercent: number;
  onZoomIn: () => void;
  onZoomOut: () => void;
  onFit: () => void;
  isFullscreen: boolean;
  /** Omit to hide the fullscreen button. */
  onToggleFullscreen?: () => void;
  /** Jump to the cell or group the query names; returns false when nothing matches. */
  onSearch?: (query: string) => boolean;
  searchPlaceholder?: string;
  searchLabel?: string;
  /** Feature controls (direction toggle, download selection) placed before fullscreen. */
  extra?: ReactNode;
}

const iconButtonClass = "btn btn-ghost btn-sm btn-square";

/** Zoom, fit, jump-to search, and fullscreen controls above a chip canvas. */
export function ChipCanvasToolbar({
  zoomPercent,
  onZoomIn,
  onZoomOut,
  onFit,
  isFullscreen,
  onToggleFullscreen,
  onSearch,
  searchPlaceholder = "Jump to…",
  searchLabel = "Jump to cell",
  extra,
}: ChipCanvasToolbarProps) {
  const [query, setQuery] = useState("");
  const [notFound, setNotFound] = useState(false);
  const errorId = useId();

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!onSearch || query.trim() === "") return;
    setNotFound(!onSearch(query.trim()));
  };

  return (
    <div className="flex flex-wrap items-center gap-2">
      <div
        role="group"
        aria-label="Zoom"
        className="flex items-center gap-0.5 rounded-field border border-base-300 bg-base-100 p-0.5"
      >
        <button
          type="button"
          className={iconButtonClass}
          aria-label="Zoom out"
          title="Zoom out (-)"
          onClick={onZoomOut}
        >
          <Minus className="size-4" aria-hidden="true" />
        </button>
        <span className="min-w-12 text-center text-xs tabular-nums text-base-content/70">
          {zoomPercent}%
        </span>
        <button
          type="button"
          className={iconButtonClass}
          aria-label="Zoom in"
          title="Zoom in (+)"
          onClick={onZoomIn}
        >
          <Plus className="size-4" aria-hidden="true" />
        </button>
        <button
          type="button"
          className={iconButtonClass}
          aria-label="Fit to screen"
          title="Fit to screen (0)"
          onClick={onFit}
        >
          <Scan className="size-4" aria-hidden="true" />
        </button>
      </div>

      {onSearch && (
        <form role="search" className="flex items-center gap-2" onSubmit={submit}>
          <label className="input input-sm w-48">
            <Search className="size-4 opacity-60" aria-hidden="true" />
            <input
              type="search"
              value={query}
              aria-label={searchLabel}
              aria-invalid={notFound || undefined}
              aria-describedby={notFound ? errorId : undefined}
              placeholder={searchPlaceholder}
              onChange={(event) => {
                setQuery(event.target.value);
                setNotFound(false);
              }}
            />
          </label>
          {notFound && (
            <span id={errorId} role="status" className="text-xs text-error">
              No match
            </span>
          )}
        </form>
      )}

      <div className="ml-auto flex flex-wrap items-center gap-2">
        {extra}
        {onToggleFullscreen && (
          <button
            type="button"
            className={iconButtonClass}
            aria-label={isFullscreen ? "Exit fullscreen" : "Fullscreen"}
            aria-pressed={isFullscreen}
            title={isFullscreen ? "Exit fullscreen (Esc)" : "Fullscreen"}
            onClick={onToggleFullscreen}
          >
            {isFullscreen ? (
              <Minimize className="size-4" aria-hidden="true" />
            ) : (
              <Maximize className="size-4" aria-hidden="true" />
            )}
          </button>
        )}
      </div>
    </div>
  );
}
