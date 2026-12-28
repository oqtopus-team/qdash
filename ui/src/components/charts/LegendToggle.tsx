import type { ReactNode } from "react";

interface LegendToggleProps {
  id: string;
  visible: boolean;
  onToggle: (id: string) => void;
  onIsolate: (id: string) => void;
  children: ReactNode;
}

/**
 * Legend button of one series: a click shows or hides it, and a double click isolates it. The two
 * clicks of a double click cancel out, so `onIsolate` sees the visibility from before them.
 */
export function LegendToggle({ id, visible, onToggle, onIsolate, children }: LegendToggleProps) {
  return (
    <button
      type="button"
      aria-pressed={visible}
      title="Click to show or hide, double-click to isolate"
      className="btn btn-ghost btn-xs h-auto min-h-6 max-w-full flex-wrap gap-x-4 gap-y-0 border-transparent bg-transparent font-normal shadow-none hover:bg-base-200 whitespace-normal text-base-content/80"
      onClick={() => onToggle(id)}
      onDoubleClick={() => onIsolate(id)}
    >
      {children}
    </button>
  );
}
