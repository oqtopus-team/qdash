import { Columns3 } from "lucide-react";

import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "../DropdownMenu";

interface ToggleableColumn {
  id: string;
  label: string;
  visible: boolean;
  canHide: boolean;
}

interface DataTableColumnToggleProps {
  columns: ToggleableColumn[];
  onToggle: (columnId: string, visible: boolean) => void;
}

/** Menu of column checkboxes; the last visible column cannot be hidden. */
export function DataTableColumnToggle({ columns, onToggle }: DataTableColumnToggleProps) {
  const visibleCount = columns.filter((column) => column.visible).length;
  const hiddenCount = columns.length - visibleCount;

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          className="btn btn-ghost btn-xs sm:btn-sm"
          aria-label={hiddenCount > 0 ? `Columns, ${hiddenCount} hidden` : "Columns"}
        >
          <Columns3 data-icon="inline-start" aria-hidden="true" />
          Columns
          {hiddenCount > 0 && (
            <span className="badge badge-ghost badge-xs" aria-hidden="true">
              {visibleCount}/{columns.length}
            </span>
          )}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="max-h-80">
        <DropdownMenuLabel>Visible columns</DropdownMenuLabel>
        <DropdownMenuSeparator />
        {columns.map((column) => (
          <DropdownMenuCheckboxItem
            key={column.id}
            checked={column.visible}
            disabled={!column.canHide || (column.visible && visibleCount <= 1)}
            onCheckedChange={(checked) => onToggle(column.id, checked)}
            onSelect={(event) => event.preventDefault()}
          >
            {column.label}
          </DropdownMenuCheckboxItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
