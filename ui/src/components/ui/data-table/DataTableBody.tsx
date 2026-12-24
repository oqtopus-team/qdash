import { FlexRender } from "@tanstack/react-table";
import {
  measureElement as measureRowElement,
  observeElementRect,
  useVirtualizer,
} from "@tanstack/react-virtual";
import type { Ref } from "react";

import type { DataTableRow } from "./tableModel";

const ESTIMATED_ROW_HEIGHT = 33;
const VIRTUAL_OVERSCAN = 10;
// Used until the scroll element reports a size, and whenever it reports none (hidden or
// layout-less environments), so the table never collapses to zero rendered rows.
const FALLBACK_VIEWPORT_HEIGHT = 600;

interface BodyRowProps<TData extends object> {
  row: DataTableRow<TData>;
  ariaRowIndex?: number;
  className?: string;
  dataIndex?: number;
  rowRef?: Ref<HTMLTableRowElement>;
}

function BodyRow<TData extends object>({
  row,
  ariaRowIndex,
  className = "",
  dataIndex,
  rowRef,
}: BodyRowProps<TData>) {
  return (
    <tr
      ref={rowRef}
      data-index={dataIndex}
      aria-rowindex={ariaRowIndex}
      className={`transition-colors hover:bg-base-200/80 ${className}`}
    >
      {row.getVisibleCells().map((cell) => {
        const meta = cell.column.columnDef.meta;
        return (
          <td key={cell.id} className={`${meta?.className || "text-center"} text-sm px-2 sm:px-4`}>
            <FlexRender cell={cell} />
          </td>
        );
      })}
    </tr>
  );
}

interface DataTableBodyProps<TData extends object> {
  rows: DataTableRow<TData>[];
}

export function DataTableBody<TData extends object>({ rows }: DataTableBodyProps<TData>) {
  return (
    <tbody>
      {rows.map((row) => (
        <BodyRow key={row.id} row={row} />
      ))}
    </tbody>
  );
}

interface VirtualizedDataTableBodyProps<TData extends object> extends DataTableBodyProps<TData> {
  /** Zero-based index of the first row on the current page within all filtered rows. */
  rowOffset: number;
  columnCount: number;
  getScrollElement: () => HTMLDivElement | null;
}

/**
 * Renders only the rows near the viewport of `getScrollElement`, padding the rest with spacer
 * rows so the native table layout and the sticky header keep working.
 */
export function VirtualizedDataTableBody<TData extends object>({
  rows,
  rowOffset,
  columnCount,
  getScrollElement,
}: VirtualizedDataTableBodyProps<TData>) {
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement,
    estimateSize: () => ESTIMATED_ROW_HEIGHT,
    overscan: VIRTUAL_OVERSCAN,
    getItemKey: (index) => rows[index].id,
    initialRect: { width: 0, height: FALLBACK_VIEWPORT_HEIGHT },
    observeElementRect: (instance, callback) =>
      observeElementRect(instance, (rect) =>
        callback(rect.height > 0 ? rect : { ...rect, height: FALLBACK_VIEWPORT_HEIGHT }),
      ),
    measureElement: (element, entry, instance) => {
      const height = measureRowElement(element, entry, instance);
      return height > 0 ? height : ESTIMATED_ROW_HEIGHT;
    },
  });

  const items = virtualizer.getVirtualItems();
  const paddingTop = items.length > 0 ? items[0].start : 0;
  const paddingBottom =
    items.length > 0 ? virtualizer.getTotalSize() - items[items.length - 1].end : 0;

  return (
    <tbody>
      {paddingTop > 0 && (
        <tr aria-hidden="true">
          <td colSpan={columnCount} className="p-0" style={{ height: paddingTop }} />
        </tr>
      )}
      {items.map((item) => (
        <BodyRow
          key={item.key}
          row={rows[item.index]}
          dataIndex={item.index}
          rowRef={virtualizer.measureElement}
          // Header row is aria-rowindex 1, so body rows start at 2.
          ariaRowIndex={rowOffset + item.index + 2}
          // Index-based striping: spacer rows would break DaisyUI's nth-child zebra.
          className={item.index % 2 === 1 ? "bg-base-200" : ""}
        />
      ))}
      {paddingBottom > 0 && (
        <tr aria-hidden="true">
          <td colSpan={columnCount} className="p-0" style={{ height: paddingBottom }} />
        </tr>
      )}
    </tbody>
  );
}
