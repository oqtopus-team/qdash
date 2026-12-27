interface CdfLegendItem {
  id: string;
  label: string;
  color: string;
  n: number;
  median: number;
  visible: boolean;
}

interface CdfLegendProps {
  items: readonly CdfLegendItem[];
  onToggle: (id: string) => void;
  onIsolate: (id: string) => void;
}

/**
 * One button per series: a click shows or hides it, and a double click isolates it. The two
 * clicks of a double click cancel out, so `onIsolate` sees the visibility from before them.
 */
export function CdfLegend({ items, onToggle, onIsolate }: CdfLegendProps) {
  return (
    <ul className="flex flex-wrap justify-center gap-x-2 px-2 pt-1">
      {items.map(({ id, label, color, n, median, visible }) => (
        <li key={id} className="max-w-full">
          <button
            type="button"
            aria-pressed={visible}
            title="Click to show or hide, double-click to isolate"
            className="btn btn-ghost btn-xs h-auto min-h-6 max-w-full flex-wrap gap-x-4 gap-y-0 border-transparent bg-transparent font-normal shadow-none hover:bg-base-200 whitespace-normal text-base-content/80"
            onClick={() => onToggle(id)}
            onDoubleClick={() => onIsolate(id)}
          >
            <LegendEntry color={color} visible={visible} lineClass="border-t-2">
              {`${label} (n=${n})`}
            </LegendEntry>
            <LegendEntry color={color} visible={visible} lineClass="border-t border-dashed">
              {`${items.length > 1 ? `${label} ` : ""}Median: ${median.toFixed(2)}`}
            </LegendEntry>
          </button>
        </li>
      ))}
    </ul>
  );
}

interface LegendEntryProps {
  color: string;
  visible: boolean;
  lineClass: string;
  children: string;
}

function LegendEntry({ color, visible, lineClass, children }: LegendEntryProps) {
  return (
    <span className="flex min-w-0 items-center gap-1.5 text-left">
      <span
        aria-hidden="true"
        className={`w-5 shrink-0 ${lineClass} ${visible ? "" : "opacity-30"}`}
        style={{ borderColor: color }}
      />
      <span className={`min-w-0 break-words ${visible ? "" : "line-through"}`}>{children}</span>
    </span>
  );
}
