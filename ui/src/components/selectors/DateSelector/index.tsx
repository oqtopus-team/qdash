"use client";

import { useMemo } from "react";

import { useGetChipDates } from "@/client/chip/chip";
import { Combobox } from "@/components/ui/Combobox";
import type { SelectOption } from "@/components/ui/selectOptions";

interface DateSelectorProps {
  chipId: string;
  selectedDate: string;
  onDateSelect: (date: string) => void;
  disabled?: boolean;
}

const PLACEHOLDER = "Select a date";
const LATEST_ONLY: SelectOption[] = [{ value: "latest", label: "Latest" }];

/**
 * Component for selecting a date from available dates
 */
export function DateSelector({
  chipId,
  selectedDate,
  onDateSelect,
  disabled = false,
}: DateSelectorProps) {
  const {
    data: datesResponse,
    isLoading,
    isError,
  } = useGetChipDates(chipId, {
    query: {
      enabled: !disabled && !!chipId,
    },
  });

  // Format date string for display (YYYYMMDD -> YYYY/MM/DD)
  const formatDate = (dateStr: string): string => {
    if (dateStr === "latest") return "Latest";
    return `${dateStr.slice(0, 4)}/${dateStr.slice(4, 6)}/${dateStr.slice(6, 8)}`;
  };

  const handleChange = (date: string | null) => {
    onDateSelect(date ?? "");
  };

  // Always include "latest" option, add other dates if available
  const dateOptions = useMemo<SelectOption[]>(() => {
    const dates = ["latest"];

    // Add additional dates only if they are available and valid
    if (datesResponse?.data?.data && Array.isArray(datesResponse.data.data)) {
      dates.push(...datesResponse.data.data.sort((a, b) => b.localeCompare(a))); // Sort dates in descending order
    }

    return dates.map((date) => ({
      value: date,
      label: formatDate(date),
    }));
  }, [datesResponse]);

  // Show loading state but keep the current selection visible
  if (isLoading) {
    return (
      <div className="w-full animate-pulse">
        <div className="h-[38px] bg-base-300 rounded"></div>
      </div>
    );
  }

  // Show error state but keep "latest" option available
  if (isError) {
    return (
      <Combobox
        options={LATEST_ONLY}
        value="latest"
        onValueChange={handleChange}
        disabled={disabled}
        aria-label="Date"
      />
    );
  }

  return (
    <Combobox
      options={dateOptions}
      value={selectedDate || null}
      onValueChange={handleChange}
      placeholder={PLACEHOLDER}
      disabled={disabled}
      aria-label="Date"
    />
  );
}
