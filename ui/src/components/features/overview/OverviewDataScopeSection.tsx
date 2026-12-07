"use client";

import type { CooldownResponse } from "@/schemas";
import { ChipSelector } from "@/components/selectors/ChipSelector";
import { CooldownSelector } from "@/components/selectors/CooldownSelector";
import { PageFiltersBar } from "@/components/ui/PageFiltersBar";
import { TimeRangeSelector } from "@/components/ui/TimeRangeSelector";
import type { SelectionMode } from "@/hooks/url-state/types";

interface OverviewDataScopeSectionProps {
  selectedChip: string;
  selectedCooldownId: string | null;
  selectionMode: SelectionMode;
  startDate: string;
  endDate: string;
  onChipSelect: (chipId: string) => void;
  onCooldownPick: (cooldown: CooldownResponse) => void;
  onSelectionModeChange: (mode: SelectionMode) => void;
  onStartDateChange: (value: string) => void;
  onEndDateChange: (value: string) => void;
  onQuickRange: (days: number) => void;
}

/** Chip, cooldown, value selection and time range filters that scope the overview data. */
export function OverviewDataScopeSection({
  selectedChip,
  selectedCooldownId,
  selectionMode,
  startDate,
  endDate,
  onChipSelect,
  onCooldownPick,
  onSelectionModeChange,
  onStartDateChange,
  onEndDateChange,
  onQuickRange,
}: OverviewDataScopeSectionProps) {
  return (
    <section
      aria-labelledby="overview-data-scope"
      className="rounded-[var(--radius-box)] border border-base-300 bg-base-200/45 p-3 sm:p-4"
    >
      <h2 id="overview-data-scope" className="mb-3 text-xs font-medium text-base-content/55">
        Data scope
      </h2>
      <div className="flex flex-col gap-4">
        <PageFiltersBar className="gap-3">
          <PageFiltersBar.Group className="gap-3">
            <PageFiltersBar.Item label="Chip" className="sm:w-64">
              <ChipSelector selectedChip={selectedChip} onChipSelect={onChipSelect} />
            </PageFiltersBar.Item>
            <PageFiltersBar.Item
              label="Cooldown"
              className="sm:w-56 [&:not(:has(.cooldown-selector-control))]:hidden"
            >
              <CooldownSelector
                chipId={selectedChip}
                selectedCooldownId={selectedCooldownId}
                autoPickActive={false}
                onPick={onCooldownPick}
              />
            </PageFiltersBar.Item>
          </PageFiltersBar.Group>

          <PageFiltersBar.Group position="end" className="items-start sm:items-end">
            <PageFiltersBar.Item label="Value selection">
              <div className="space-y-1">
                <span className="hidden text-xs font-medium text-base-content/55 sm:block">
                  Value selection
                </span>
                <div className="join overflow-hidden rounded-lg">
                  {(["latest", "best", "average"] as const).map((mode) => (
                    <button
                      key={mode}
                      type="button"
                      aria-pressed={selectionMode === mode}
                      className={`join-item btn btn-sm ${
                        selectionMode === mode ? "btn-primary" : ""
                      }`}
                      onClick={() => onSelectionModeChange(mode)}
                    >
                      {mode[0].toUpperCase() + mode.slice(1)}
                    </button>
                  ))}
                </div>
              </div>
            </PageFiltersBar.Item>
          </PageFiltersBar.Group>
        </PageFiltersBar>

        <div className="border-t border-base-300 pt-3">
          <TimeRangeSelector
            collapsible
            startDate={startDate}
            endDate={endDate}
            onStartDateChange={onStartDateChange}
            onEndDateChange={onEndDateChange}
            onQuickRange={onQuickRange}
          />
        </div>
      </div>
    </section>
  );
}
