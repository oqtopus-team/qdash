import { Calendar } from "lucide-react";
import { useId, useState, type Ref } from "react";
import { DayPicker } from "react-day-picker";

import {
  DAY_PICKER_CLASS_NAMES,
  DayPickerChevron,
  PICKER_ICON_SIZE,
  PICKER_TRIGGER_SIZE,
  type PickerSize,
} from "@/components/ui/DateTimePicker/dayPickerTheme";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/Popover";
import { dateToDateInput } from "@/lib/utils/datetime";

const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

interface DatePickerProps {
  /** A `yyyy-MM-dd` day, or "" when unset. */
  value: string;
  onChange: (value: string) => void;
  /** Trigger id, so an external `<label htmlFor>` names it. */
  id?: string;
  /** Renders a label above the trigger; omit when the caller provides its own label. */
  label?: string;
  /** Accessible name for the trigger when there is no visible label. */
  ariaLabel?: string;
  placeholder?: string;
  /** Earliest selectable day, `yyyy-MM-dd`. */
  min?: string;
  /** Latest selectable day, `yyyy-MM-dd`. */
  max?: string;
  disabled?: boolean;
  /** Offers a Clear button that emits "". */
  clearable?: boolean;
  size?: PickerSize;
  error?: boolean;
  ariaInvalid?: boolean;
  ariaDescribedBy?: string;
  ariaRequired?: boolean;
  autoFocus?: boolean;
  buttonRef?: Ref<HTMLButtonElement>;
  className?: string;
}

/** A browser-local midnight for a `yyyy-MM-dd` day; only its year, month, and day are used. */
function parseDay(value: string | undefined): Date | undefined {
  if (!value || !DATE_PATTERN.test(value)) return undefined;
  const [year, month, day] = value.split("-").map(Number);
  const date = new Date(year, month - 1, day);
  return date.getMonth() === month - 1 ? date : undefined;
}

function formatDay(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

/**
 * Date field: a trigger showing a `yyyy-MM-dd` day that opens a calendar with a Today button,
 * and a Clear button when `clearable`. "Today" is the day in the display time zone.
 */
export function DatePicker({
  value,
  onChange,
  id,
  label,
  ariaLabel,
  placeholder = "Not set",
  min,
  max,
  disabled = false,
  clearable = false,
  size = "md",
  error = false,
  ariaInvalid,
  ariaDescribedBy,
  ariaRequired,
  autoFocus,
  buttonRef,
  className = "",
}: DatePickerProps) {
  const generatedId = useId();
  const triggerId = id ?? `${generatedId}-trigger`;
  const nameId = `${generatedId}-name`;
  const valueId = `${generatedId}-value`;
  const [open, setOpen] = useState(false);

  const selected = parseDay(value);
  const minDate = parseDay(min);
  const maxDate = parseDay(max);
  const minDay = minDate ? min : undefined;
  const maxDay = maxDate ? max : undefined;
  const todayKey = dateToDateInput(new Date());
  const today = parseDay(todayKey);
  const name = ariaLabel ?? label;

  // Fixed-width `yyyy-MM-dd` strings order the same lexically and chronologically.
  const isInRange = (day: string) => (!minDay || day >= minDay) && (!maxDay || day <= maxDay);

  const commit = (day: string) => {
    if (day && !isInRange(day)) return;
    onChange(day);
    setOpen(false);
  };

  const disabledDays = [
    ...(minDate ? [{ before: minDate }] : []),
    ...(maxDate ? [{ after: maxDate }] : []),
  ];

  return (
    <div className={label ? "form-control w-full" : "contents"}>
      {label && (
        <label className="label" htmlFor={triggerId}>
          <span className="label-text" id={ariaLabel ? undefined : nameId}>
            {label}
          </span>
        </label>
      )}
      {ariaLabel && (
        <span id={nameId} className="sr-only">
          {ariaLabel}
        </span>
      )}
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          id={triggerId}
          ref={buttonRef}
          type="button"
          // A select-only combobox: it supports `aria-required` and announces its text value.
          role="combobox"
          aria-haspopup="dialog"
          disabled={disabled}
          autoFocus={autoFocus}
          onKeyDown={(event) => {
            // Combobox keyboard convention: ArrowDown opens the popup.
            if (event.key === "ArrowDown" && !disabled && !open) {
              event.preventDefault();
              setOpen(true);
            }
          }}
          aria-labelledby={name ? `${nameId} ${valueId}` : undefined}
          aria-invalid={ariaInvalid ?? (error || undefined)}
          aria-describedby={ariaDescribedBy}
          aria-required={ariaRequired}
          className={`input input-bordered w-full cursor-pointer items-center justify-start text-left disabled:cursor-not-allowed ${PICKER_TRIGGER_SIZE[size]} ${error ? "input-error" : ""} ${className}`}
        >
          <Calendar
            className={`${PICKER_ICON_SIZE[size]} shrink-0 text-base-content/60`}
            aria-hidden="true"
          />
          <span
            id={valueId}
            className={`truncate tabular-nums ${selected ? "" : "text-base-content/50"}`}
          >
            {selected ? value : placeholder}
          </span>
        </PopoverTrigger>
        <PopoverContent
          align="start"
          aria-label={name ? `Choose ${name}` : "Choose date"}
          className="w-auto p-3"
        >
          <DayPicker
            mode="single"
            required
            autoFocus
            selected={selected}
            onSelect={(day) => day && commit(formatDay(day))}
            defaultMonth={selected ?? today}
            today={today}
            disabled={disabledDays}
            showOutsideDays
            classNames={DAY_PICKER_CLASS_NAMES}
            components={{ Chevron: DayPickerChevron }}
          />
          <div className="mt-3 flex items-center gap-2 border-t border-base-content/10 pt-3">
            <button
              type="button"
              className="btn btn-ghost btn-xs tabular-nums"
              disabled={!isInRange(todayKey)}
              onClick={() => commit(todayKey)}
            >
              Today
            </button>
            {clearable && (
              <button
                type="button"
                className="btn btn-ghost btn-xs ml-auto"
                disabled={!value}
                onClick={() => commit("")}
              >
                Clear
              </button>
            )}
          </div>
        </PopoverContent>
      </Popover>
    </div>
  );
}
