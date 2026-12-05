"use client";

import { DateTimePicker } from "@/components/ui/DateTimePicker";
import type { TimeRangeState } from "@/types/analysis";

function LockToggleButton({
  isLocked,
  onToggle,
  lockTitle,
  unlockTitle,
}: {
  isLocked: boolean;
  onToggle: () => void;
  lockTitle: string;
  unlockTitle: string;
}) {
  return (
    <button
      className={`btn btn-sm mt-8 w-20 ${isLocked ? "btn-primary" : "btn-ghost"}`}
      onClick={onToggle}
      title={isLocked ? unlockTitle : lockTitle}
    >
      <svg
        data-icon="inline-start"
        xmlns="http://www.w3.org/2000/svg"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        {isLocked ? (
          <>
            <rect x="3" y="11" width="18" height="11" rx="2" ry="2" />
            <path d="M7 11V7a5 5 0 0 1 10 0v4" />
          </>
        ) : (
          <>
            <rect x="3" y="11" width="18" height="11" rx="2" ry="2" />
            <path d="M7 11V7a5 5 0 0 1 9.9-1" />
          </>
        )}
      </svg>
      {isLocked ? "Fixed" : "Auto"}
    </button>
  );
}

interface TimeSeriesTimeRangeControlsProps {
  timeRange: TimeRangeState;
  disabled: boolean;
  lockStatusDescription: string;
  onStartAtChange: (value: string) => void;
  onEndAtChange: (value: string) => void;
  onToggleStartAtLock: () => void;
  onToggleEndAtLock: () => void;
}

/** From/To pickers whose ends can be fixed or follow the refresh time. */
export function TimeSeriesTimeRangeControls({
  timeRange,
  disabled,
  lockStatusDescription,
  onStartAtChange,
  onEndAtChange,
  onToggleStartAtLock,
  onToggleEndAtLock,
}: TimeSeriesTimeRangeControlsProps) {
  return (
    <div className="mt-4">
      <span className="text-sm font-medium mb-2 block">Time Range</span>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <div className="flex items-start gap-2">
          <div className="flex-1">
            <DateTimePicker
              label="From"
              value={timeRange.startAt}
              onChange={onStartAtChange}
              disabled={disabled}
            />
          </div>
          <LockToggleButton
            isLocked={timeRange.isStartAtLocked}
            onToggle={onToggleStartAtLock}
            lockTitle="Lock start time"
            unlockTitle="Unlock start time"
          />
        </div>
        <div className="flex items-start gap-2">
          <div className="flex-1">
            <DateTimePicker
              label="To"
              value={timeRange.endAt}
              onChange={onEndAtChange}
              disabled={disabled}
            />
          </div>
          <LockToggleButton
            isLocked={timeRange.isEndAtLocked}
            onToggle={onToggleEndAtLock}
            lockTitle="Lock end time"
            unlockTitle="Unlock end time"
          />
        </div>
      </div>
      <div className="mt-2 text-xs text-base-content/70 flex items-center gap-1">
        <svg
          xmlns="http://www.w3.org/2000/svg"
          className="w-4 h-4"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <circle cx="12" cy="12" r="10" />
          <line x1="12" y1="16" x2="12" y2="12" />
          <line x1="12" y1="8" x2="12" y2="8" />
        </svg>
        {lockStatusDescription}
      </div>
    </div>
  );
}
