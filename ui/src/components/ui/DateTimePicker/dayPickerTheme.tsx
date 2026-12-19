import { ChevronLeft, ChevronRight } from "lucide-react";
import type { ChevronProps, ClassNames } from "react-day-picker";

/** Shared `react-day-picker` chrome for `DatePicker` and `DateTimePicker`. */
export function DayPickerChevron({ orientation, className }: ChevronProps) {
  const Icon = orientation === "left" ? ChevronLeft : ChevronRight;
  return <Icon className={className} aria-hidden="true" />;
}

export const DAY_PICKER_CLASS_NAMES: Partial<ClassNames> = {
  root: "relative",
  months: "flex flex-col",
  month: "space-y-2",
  month_caption: "flex h-8 items-center justify-center",
  caption_label: "text-sm font-medium",
  nav: "absolute inset-x-0 top-0 flex items-center justify-between",
  button_previous: "btn btn-ghost btn-sm btn-square",
  button_next: "btn btn-ghost btn-sm btn-square",
  chevron: "size-4",
  month_grid: "border-collapse",
  weekdays: "",
  weekday: "size-9 text-center text-xs font-normal text-base-content/60",
  week: "",
  day: "p-0 text-center",
  day_button:
    "btn btn-ghost btn-sm btn-square size-9 font-normal tabular-nums hover:bg-base-200 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-primary",
  selected:
    "[&>button]:bg-primary [&>button]:text-primary-content [&>button]:hover:bg-primary [&>button]:font-semibold",
  today: "[&>button]:ring-1 [&>button]:ring-inset [&>button]:ring-primary/60",
  outside: "[&>button]:text-base-content/40",
  disabled: "[&>button]:pointer-events-none [&>button]:opacity-40",
  hidden: "invisible",
};

export type PickerSize = "xs" | "sm" | "md";

/** Trigger classes per size; full class names so Tailwind keeps them. */
export const PICKER_TRIGGER_SIZE: Record<PickerSize, string> = {
  xs: "input-xs gap-1.5",
  sm: "input-sm gap-2",
  md: "gap-2",
};

export const PICKER_ICON_SIZE: Record<PickerSize, string> = {
  xs: "size-3",
  sm: "size-3.5",
  md: "size-4",
};
