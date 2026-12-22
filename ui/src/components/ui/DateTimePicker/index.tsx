import { format as formatDate } from "date-fns";
import { Calendar } from "lucide-react";
import { useId, useState } from "react";
import { DayPicker } from "react-day-picker";

import {
  DAY_PICKER_CLASS_NAMES,
  DayPickerChevron,
  PICKER_ICON_SIZE,
  PICKER_TRIGGER_SIZE,
  type PickerSize,
} from "@/components/ui/DateTimePicker/dayPickerTheme";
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
  /** Renders a label above the trigger; omit when the caller provides its own label. */
  label?: string;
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
  /** Trigger id, so an external `<label htmlFor>` names it. */
  id?: string;
  size?: PickerSize;
  error?: boolean;
  ariaInvalid?: boolean;
  ariaDescribedBy?: string;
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
  id,
  size = "md",
  error = false,
  ariaInvalid,
  ariaDescribedBy,
}: DateTimePickerProps) {
  const generatedId = useId();
  const triggerId = id ?? `${generatedId}-trigger`;
  const nameId = `${generatedId}-name`;
  const valueId = `${generatedId}-value`;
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
      <Popover open={open} onOpenChange={handleOpenChange}>
        <PopoverTrigger
          id={triggerId}
          type="button"
          disabled={disabled}
          aria-labelledby={name ? `${nameId} ${valueId}` : undefined}
          aria-invalid={ariaInvalid ?? (error || undefined)}
          aria-describedby={ariaDescribedBy}
          className={`input input-bordered w-full cursor-pointer items-center justify-start text-left disabled:cursor-not-allowed ${PICKER_TRIGGER_SIZE[size]} ${error ? "input-error" : ""}`}
        >
          <Calendar
            className={`${PICKER_ICON_SIZE[size]} shrink-0 text-base-content/60`}
            aria-hidden="true"
          />
          <span
            id={valueId}
            className={`truncate tabular-nums ${displayValue ? "" : "text-base-content/50"}`}
          >
            {displayValue || "Not set"}
          </span>
        </PopoverTrigger>
        <PopoverContent
          align="start"
          aria-label={name ? `Choose ${name}` : "Choose date and time"}
          className="w-auto p-3"
        >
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
