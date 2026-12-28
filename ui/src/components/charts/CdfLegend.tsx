import { LegendToggle } from "@/components/charts/LegendToggle";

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

/** One toggle per series, labeled with its sample count and median. */
export function CdfLegend({ items, onToggle, onIsolate }: CdfLegendProps) {
  return (
    <ul className="flex flex-wrap justify-center gap-x-2 px-2 pt-1">
      {items.map(({ id, label, color, n, median, visible }) => (
        <li key={id} className="max-w-full">
          <LegendToggle id={id} visible={visible} onToggle={onToggle} onIsolate={onIsolate}>
            <LegendEntry color={color} visible={visible} lineClass="border-t-2">
              {`${label} (n=${n})`}
            </LegendEntry>
            <LegendEntry color={color} visible={visible} lineClass="border-t border-dashed">
              {`${items.length > 1 ? `${label} ` : ""}Median: ${median.toFixed(2)}`}
            </LegendEntry>
          </LegendToggle>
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
