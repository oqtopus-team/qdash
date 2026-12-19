import { format as formatDate } from "date-fns";
import { Calendar, ChevronLeft, ChevronRight } from "lucide-react";
import { useId, useState } from "react";
import { DayPicker, type ChevronProps, type ClassNames } from "react-day-picker";

import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/Popover";
import {
  dateTimeLocalToDate,
  dateToDateTimeLocal,
  toDateTimeLocal,
  toIsoSeconds,
} from "@/lib/utils/datetime";

/**
 * `iso`: `value`, `min`, `max`, and `onChange` use ISO 8601 strings with an offset.
 * `local`: they use `datetime-local` strings (`yyyy-MM-ddTHH:mm`) that are already wall-clock
 * time in the display time zone, shown and emitted verbatim (see issue #1107).
 */
type DateTimeValueFormat = "iso" | "local";

interface DateTimePickerProps {
  label: string;
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  valueFormat?: DateTimeValueFormat;
  /** Earliest selectable day, in the same format as `value`. */
  min?: string;
  /** Latest selectable day, in the same format as `value`. */
  max?: string;
  /** Accessible name for the trigger; defaults to `label`. */
  ariaLabel?: string;
}

const TIME_PATTERN = /^\d{2}:\d{2}$/;

interface LocalParts {
  /** Calendar day as a browser-local midnight; used only for its year, month, and day. */
  day: Date;
  dayKey: string;
  time: string;
}

function parseLocal(value: string): LocalParts | null {
  if (dateTimeLocalToDate(value) === null) return null;
  const [dayKey, time] = value.split("T");
  const [year, month, day] = dayKey.split("-").map(Number);
  return { day: new Date(year, month - 1, day), dayKey, time };
}

function toLocal(value: string | undefined, valueFormat: DateTimeValueFormat): string {
  if (!value) return "";
  // Local values are already in the display time zone; converting them again would shift them.
  return valueFormat === "local" ? value : toDateTimeLocal(value);
}

function DayPickerChevron({ orientation, className }: ChevronProps) {
  const Icon = orientation === "left" ? ChevronLeft : ChevronRight;
  return <Icon className={className} aria-hidden="true" />;
}

const DAY_PICKER_CLASS_NAMES: Partial<ClassNames> = {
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

/**
 * Date and time field: a trigger showing the current value that opens a calendar, an `HH:mm`
 * time input, and quick-set buttons. Dates are wall-clock time in the display time zone.
 */
export function DateTimePicker({
  label,
  value,
  onChange,
  disabled = false,
  valueFormat = "iso",
  min,
  max,
  ariaLabel,
}: DateTimePickerProps) {
  const id = useId();
  const triggerId = `${id}-trigger`;
  const nameId = `${id}-name`;
  const valueId = `${id}-value`;
  const [open, setOpen] = useState(false);
  // Holds an incomplete time while the user edits it, so a half-typed value is not reset.
  const [timeDraft, setTimeDraft] = useState<string | null>(null);

  const localValue = toLocal(value, valueFormat);
  const parts = parseLocal(localValue);
  const minParts = parseLocal(toLocal(min, valueFormat));
  const maxParts = parseLocal(toLocal(max, valueFormat));
  const minLocal = minParts ? toLocal(min, valueFormat) : undefined;
  const maxLocal = maxParts ? toLocal(max, valueFormat) : undefined;
  const today = parseLocal(dateToDateTimeLocal(new Date()))?.day;
  const displayValue = localValue.replace("T", " ");
  const name = ariaLabel ?? label;

  // Fixed-width `yyyy-MM-ddTHH:mm` strings order the same lexically and chronologically.
  const isInRange = (local: string) =>
    (!minLocal || local >= minLocal) && (!maxLocal || local <= maxLocal);
  const clamp = (local: string) => {
    if (minLocal && local < minLocal) return minLocal;
    if (maxLocal && local > maxLocal) return maxLocal;
    return local;
  };

  /** Commits a local value, clamped to `[min, max]`, and drops any half-typed time. */
  const commit = (local: string) => {
    setTimeDraft(null);
    const bounded = clamp(local);
    onChange(valueFormat === "local" ? bounded : toIsoSeconds(bounded));
  };

  const handleOpenChange = (next: boolean) => {
    setOpen(next);
    if (!next) setTimeDraft(null);
  };

  const nowLocal = dateToDateTimeLocal(new Date());
  const currentDayKey = parts?.dayKey ?? nowLocal.slice(0, 10);
  const quickSets = [
    { label: "Now", local: nowLocal },
    { label: "00:00", local: `${currentDayKey}T00:00` },
    { label: "23:59", local: `${currentDayKey}T23:59` },
  ];

  const handleDaySelect = (day: Date | undefined) => {
    if (!day) return;
    commit(`${formatDate(day, "yyyy-MM-dd")}T${parts?.time ?? "00:00"}`);
  };

  const handleTimeChange = (time: string) => {
    if (TIME_PATTERN.test(time)) {
      commit(`${currentDayKey}T${time}`);
    } else {
      setTimeDraft(time);
    }
  };

  const disabledDays = [
    ...(minParts ? [{ before: minParts.day }] : []),
    ...(maxParts ? [{ after: maxParts.day }] : []),
  ];

  return (
    <div className="form-control w-full">
      <label className="label" htmlFor={triggerId}>
        <span className="label-text" id={ariaLabel ? undefined : nameId}>
          {label}
        </span>
      </label>
      {ariaLabel && (
        <span id={nameId} className="sr-only">
          {ariaLabel}
        </span>
      )}
      <Popover open={open} onOpenChange={handleOpenChange}>
        <PopoverTrigger
          id={triggerId}
          type="button"
          disabled={disabled}
          aria-labelledby={`${nameId} ${valueId}`}
          className="input input-bordered w-full cursor-pointer items-center justify-start gap-2 text-left disabled:cursor-not-allowed"
        >
          <Calendar className="size-4 shrink-0 text-base-content/60" aria-hidden="true" />
          <span
            id={valueId}
            className={`truncate tabular-nums ${displayValue ? "" : "text-base-content/50"}`}
          >
            {displayValue || "Not set"}
          </span>
        </PopoverTrigger>
        <PopoverContent align="start" aria-label={`Choose ${name}`} className="w-auto p-3">
          <DayPicker
            mode="single"
            required
            autoFocus
            selected={parts?.day}
            onSelect={handleDaySelect}
            defaultMonth={parts?.day ?? today}
            today={today}
            disabled={disabledDays}
            showOutsideDays
            classNames={DAY_PICKER_CLASS_NAMES}
            components={{ Chevron: DayPickerChevron }}
          />
          <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-base-content/10 pt-3">
            <input
              type="time"
              aria-label="Time"
              className="input input-bordered input-sm w-28 tabular-nums"
              value={timeDraft ?? parts?.time ?? ""}
              onChange={(event) => handleTimeChange(event.target.value)}
            />
            <div className="join">
              {quickSets.map(({ label: quickLabel, local }) => (
                <button
                  key={quickLabel}
                  type="button"
                  className="btn btn-ghost btn-xs join-item tabular-nums"
                  disabled={!isInRange(local)}
                  onClick={() => commit(local)}
                >
                  {quickLabel}
                </button>
              ))}
            </div>
            <button
              type="button"
              className="btn btn-primary btn-xs ml-auto"
              onClick={() => handleOpenChange(false)}
            >
              Done
            </button>
          </div>
        </PopoverContent>
      </Popover>
    </div>
  );
}
