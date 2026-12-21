import { useState } from "react";

import { CalendarRange, ChevronDown } from "lucide-react";

import { DateTimePicker } from "@/components/ui/DateTimePicker";
import { dateTimeLocalToDate } from "@/lib/utils/datetime";

interface TimeRangeSelectorProps {
  startDate: string;
  endDate: string;
  onStartDateChange: (date: string) => void;
  onEndDateChange: (date: string) => void;
  onQuickRange: (days: number) => void;
  collapsible?: boolean;
}

const QUICK_RANGE_DAYS = [1, 7, 30] as const;

/** Returns the quick range (1, 7, or 30 days) that exactly matches the span, or null. */
function getActiveQuickRangeDays(startDate: string, endDate: string): number | null {
  const start = dateTimeLocalToDate(startDate);
  const end = dateTimeLocalToDate(endDate);
  if (start === null || end === null) return null;
  const diffMinutes = (end.getTime() - start.getTime()) / 60000;
  return QUICK_RANGE_DAYS.find((days) => diffMinutes === days * 24 * 60) ?? null;
}

/**
 * Time range picker with 1D / 7D / 30D quick ranges and custom From / To inputs.
 * The quick range matching the current span is highlighted.
 */
export function TimeRangeSelector({
  startDate,
  endDate,
  onStartDateChange,
  onEndDateChange,
  onQuickRange,
  collapsible = false,
}: TimeRangeSelectorProps) {
  // `startDate` / `endDate` are already datetime-local strings in the display
  // timezone (e.g. "2026-06-21T15:30"), produced by useTimeRangeSearch /
  // dateToDateTimeLocal. They must be shown and emitted verbatim, hence
  // `valueFormat="local"`. Do NOT pass them through toDateTimeLocal(): that
  // helper treats a timezone-less string as UTC and shifts it into the display
  // timezone, double-applying the offset (+9h for JST). See issue #1107.
  const activeQuickRangeDays = getActiveQuickRangeDays(startDate, endDate);
  const [showCustomRange, setShowCustomRange] = useState(
    !collapsible || activeQuickRangeDays === null,
  );

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <span className="text-sm font-medium">Time Range</span>
        <div className="join">
          {QUICK_RANGE_DAYS.map((days) => (
            <button
              key={days}
              type="button"
              aria-pressed={activeQuickRangeDays === days}
              className={`join-item btn btn-sm ${
                activeQuickRangeDays === days ? "btn-primary" : ""
              }`}
              onClick={() => {
                onQuickRange(days);
                if (collapsible) setShowCustomRange(false);
              }}
            >
              {days}D
            </button>
          ))}
        </div>
        {collapsible && (
          <button
            type="button"
            className={`btn btn-sm ${showCustomRange ? "btn-ghost bg-base-200" : "btn-ghost"}`}
            aria-expanded={showCustomRange}
            aria-controls="custom-time-range"
            onClick={() => setShowCustomRange((visible) => !visible)}
          >
            <CalendarRange data-icon="inline-start" aria-hidden="true" />
            Custom
            <ChevronDown
              data-icon="inline-end"
              className={`h-3.5 w-3.5 transition-transform ${showCustomRange ? "rotate-180" : ""}`}
              aria-hidden="true"
            />
          </button>
        )}
      </div>

      <div
        id="custom-time-range"
        className={`${showCustomRange ? "grid" : "hidden"} grid-cols-1 gap-4 sm:grid-cols-2`}
      >
        <DateTimePicker
          label="From"
          ariaLabel="Start date and time"
          valueFormat="local"
          value={startDate}
          onChange={onStartDateChange}
          max={endDate}
        />
        <DateTimePicker
          label="To"
          ariaLabel="End date and time"
          valueFormat="local"
          value={endDate}
          onChange={onEndDateChange}
          min={startDate}
        />
      </div>
    </div>
  );
}
