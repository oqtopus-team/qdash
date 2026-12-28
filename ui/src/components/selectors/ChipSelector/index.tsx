import { useMemo } from "react";

import { useListChips } from "@/client/chip/chip";
import { Combobox } from "@/components/ui/Combobox";
import type { SelectOption } from "@/components/ui/selectOptions";
import { sortChipsByDefaultPriority } from "@/lib/utils/chips";
import { formatDate } from "@/lib/utils/datetime";

interface ChipSelectorProps {
  selectedChip: string;
  onChipSelect: (chipId: string) => void;
  /** Id for the search input so a visible `<label htmlFor>` can name it */
  inputId?: string;
  /** `sm` lines up with `input-sm` fields */
  size?: "sm";
}

const PLACEHOLDER = "Select a chip";

/**
 * Component for selecting a chip from available chips
 */
export function ChipSelector({ selectedChip, onChipSelect, inputId, size }: ChipSelectorProps) {
  // Use lightweight endpoint (~0.2KB vs ~300KB with embedded data)
  const { data: chips, isLoading, isError } = useListChips();

  const sortedOptions = useMemo<SelectOption[]>(() => {
    if (!chips?.data?.chips) return [];

    return sortChipsByDefaultPriority(chips.data.chips).map((chip) => {
      const activityStatus = chip.activity_status ?? "active";
      const installedAt = chip.installed_at ? `(${formatDate(chip.installed_at)})` : "";
      const inactiveLabel = activityStatus === "inactive" ? "Inactive" : "";

      return {
        value: chip.chip_id,
        label: [chip.chip_id, installedAt, inactiveLabel].filter(Boolean).join(" "),
      };
    });
  }, [chips]);

  if (isLoading) {
    return (
      <div className="w-full animate-pulse">
        <div className={`${size === "sm" ? "h-8" : "h-[38px]"} bg-base-300 rounded`}></div>
      </div>
    );
  }

  if (isError) {
    return <div className="text-error text-sm">Failed to load chips</div>;
  }

  return (
    <Combobox
      options={sortedOptions}
      value={selectedChip || null}
      onValueChange={(chipId) => onChipSelect(chipId ?? "")}
      placeholder={PLACEHOLDER}
      id={inputId}
      className={size === "sm" ? "input-sm" : undefined}
      aria-label={inputId ? undefined : "Chip"}
    />
  );
}
