"use client";

import type { ComponentProps, ReactNode } from "react";

import Select from "react-select";

import { ChipSelector } from "@/components/selectors/ChipSelector";
import { TagSelector } from "@/components/selectors/TagSelector";
import type { MetricConfig } from "@/hooks/useMetricsConfig";
import type { ChartTheme } from "@/lib/chartTheme";
import { SELECT_CONTROL_HEIGHT } from "@/lib/react-select-theme";

interface ParameterOption {
  value: string;
  label: string;
}

interface ParameterOptionGroup {
  label: string;
  options: ParameterOption[];
}

interface TimeSeriesParameterPanelProps {
  palette: ChartTheme;
  selectedChip: string;
  onChipSelect: (chipId: string) => void;
  availableParameters: ParameterOptionGroup[];
  availableSecondaryParameters: ParameterOptionGroup[];
  currentMetricConfig: MetricConfig | null | undefined;
  secondaryMetricConfig: MetricConfig | null | undefined;
  onPrimaryParameterChange: (parameter: string) => void;
  showSecondaryAxis: boolean;
  isLoadingSecondary: boolean;
  onAddSecondaryAxis: (parameter: string) => void;
  onRemoveSecondaryAxis: () => void;
  tags: ComponentProps<typeof TagSelector>["tags"];
  selectedTag: string;
  onTagSelect: (tagId: string) => void;
  isLoadingTags: boolean;
  isRefreshDisabled: boolean;
  onRefresh: () => void;
  /** Time range controls rendered below the parameter selectors. */
  children: ReactNode;
}

/** Card with chip, primary and secondary parameter, tag, and time range selection. */
export function TimeSeriesParameterPanel({
  palette,
  selectedChip,
  onChipSelect,
  availableParameters,
  availableSecondaryParameters,
  currentMetricConfig,
  secondaryMetricConfig,
  onPrimaryParameterChange,
  showSecondaryAxis,
  isLoadingSecondary,
  onAddSecondaryAxis,
  onRemoveSecondaryAxis,
  tags,
  selectedTag,
  onTagSelect,
  isLoadingTags,
  isRefreshDisabled,
  onRefresh,
  children,
}: TimeSeriesParameterPanelProps) {
  return (
    <div className="col-span-1 lg:col-span-3 card bg-base-100 shadow-sm p-4 sm:p-8 border border-base-300">
      <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-2 mb-4 sm:mb-6">
        <h2 className="text-sm font-medium flex items-center gap-2">
          <svg
            xmlns="http://www.w3.org/2000/svg"
            className="w-4 h-4 sm:w-5 sm:h-5"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <path d="M3 3v18h18"></path>
            <path d="M18.7 8l-5.1 5.2-2.8-2.7L7 14.3"></path>
          </svg>
          Parameter Selection
        </h2>
        <button
          onClick={onRefresh}
          disabled={isRefreshDisabled}
          className="btn btn-xs sm:btn-sm btn-outline"
          title="Refresh data and time range"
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
            <path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8" />
            <path d="M21 3v5h-5" />
            <path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16" />
            <path d="M3 21v-5h5" />
          </svg>
          Refresh
        </button>
      </div>
      <div className="flex flex-col sm:flex-row w-full gap-4 sm:gap-6" role="group">
        <div className="flex-1">
          <label className="text-sm font-medium text-base-content/70">Chip</label>
          <div>
            <ChipSelector selectedChip={selectedChip} onChipSelect={onChipSelect} />
          </div>
        </div>
        <div className="flex-1">
          <label className="text-sm font-medium text-base-content/70">
            Parameter
            <span className="ml-1 text-xs text-primary">(Left Y)</span>
          </label>
          <div className="space-y-1">
            <Select<ParameterOption, false>
              options={availableParameters}
              value={
                currentMetricConfig
                  ? {
                      value: currentMetricConfig.key,
                      label: currentMetricConfig.title,
                    }
                  : null
              }
              onChange={(option) => {
                if (option) {
                  onPrimaryParameterChange(option.value);
                }
              }}
              placeholder="Select parameter"
              className="text-base-content"
              styles={{
                control: (base) => ({
                  ...base,
                  minHeight: SELECT_CONTROL_HEIGHT,
                  height: SELECT_CONTROL_HEIGHT,
                  borderRadius: "0.5rem",
                  borderColor: palette.accent,
                  borderWidth: "2px",
                }),
                valueContainer: (base) => ({
                  ...base,
                  padding: "0 0.75rem",
                }),
                menu: (base) => ({
                  ...base,
                  zIndex: 50,
                }),
              }}
            />
          </div>
        </div>
        <div className="flex-1">
          <label className="text-sm font-medium text-base-content/70">Tag</label>
          <div>
            <TagSelector
              tags={tags}
              selectedTag={selectedTag}
              onTagSelect={onTagSelect}
              disabled={isLoadingTags}
            />
          </div>
        </div>
      </div>

      {/* Secondary Axis Section */}
      <div className="mt-4 pt-4 border-t border-base-300">
        <div className="flex flex-col sm:flex-row w-full gap-4 sm:gap-6">
          <div className="space-y-1">
            <label className="text-sm font-medium text-base-content/70">
              Secondary Parameter
              <span className="ml-1 text-xs" style={{ color: palette.secondary }}>
                (Right Y)
              </span>
            </label>
            {!showSecondaryAxis ? (
              <Select<ParameterOption, false>
                options={availableSecondaryParameters}
                value={null}
                onChange={(option) => {
                  if (option) {
                    onAddSecondaryAxis(option.value);
                  }
                }}
                placeholder="+ Add to compare..."
                className="text-base-content"
                isClearable={false}
                styles={{
                  control: (base) => ({
                    ...base,
                    minHeight: SELECT_CONTROL_HEIGHT,
                    height: SELECT_CONTROL_HEIGHT,
                    borderRadius: "0.5rem",
                    borderStyle: "dashed",
                    borderColor: palette.secondary,
                  }),
                  valueContainer: (base) => ({
                    ...base,
                    padding: "0 0.75rem",
                  }),
                  menu: (base) => ({
                    ...base,
                    zIndex: 50,
                  }),
                  placeholder: (base) => ({
                    ...base,
                    color: palette.secondary,
                  }),
                }}
              />
            ) : (
              <div className="flex items-center gap-2">
                <Select<ParameterOption, false>
                  options={availableSecondaryParameters}
                  value={
                    secondaryMetricConfig
                      ? {
                          value: secondaryMetricConfig.key,
                          label: secondaryMetricConfig.title,
                        }
                      : null
                  }
                  onChange={(option) => {
                    if (option) {
                      onAddSecondaryAxis(option.value);
                    }
                  }}
                  placeholder="Select parameter"
                  className="text-base-content flex-1"
                  styles={{
                    control: (base) => ({
                      ...base,
                      minHeight: SELECT_CONTROL_HEIGHT,
                      height: SELECT_CONTROL_HEIGHT,
                      borderRadius: "0.5rem",
                      borderColor: palette.secondary,
                      borderWidth: "2px",
                    }),
                    valueContainer: (base) => ({
                      ...base,
                      padding: "0 0.75rem",
                    }),
                    menu: (base) => ({
                      ...base,
                      zIndex: 50,
                    }),
                  }}
                />
                <button
                  type="button"
                  onClick={onRemoveSecondaryAxis}
                  className="btn btn-square btn-ghost text-error"
                  title="Remove secondary axis"
                  aria-label="Remove secondary axis"
                >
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
                    <line x1="18" y1="6" x2="6" y2="18" />
                    <line x1="6" y1="6" x2="18" y2="18" />
                  </svg>
                </button>
                {isLoadingSecondary && (
                  <span className="loading loading-spinner loading-sm text-base-content/60"></span>
                )}
              </div>
            )}
          </div>
          {showSecondaryAxis && (
            <div className="sm:col-span-2 flex items-end pb-2">
              <div className="text-xs text-base-content/60 flex items-center gap-2">
                <span
                  className="inline-block w-6 border-t-2 border-dashed"
                  style={{ borderColor: palette.secondary }}
                ></span>
                <span>Dashed lines & diamond markers</span>
              </div>
            </div>
          )}
        </div>
      </div>
      {children}
    </div>
  );
}
