import { Select as SelectPrimitive } from "@base-ui/react/select";
import { Check, ChevronDown } from "lucide-react";
import { useMemo } from "react";
import { twMerge } from "tailwind-merge";

import { usePortalContainer } from "@/components/ui/portalContainer";
import {
  CHEVRON_CLASS,
  CONTROL_CLASS,
  GROUP_LABEL_CLASS,
  ITEM_CLASS,
  LIST_CLASS,
  MESSAGE_CLASS,
  POPUP_CLASS,
  TRIGGER_GROUP_CLASS,
  flattenOptions,
  isOptionGroups,
  type SelectOption,
  type SelectOptions,
} from "@/components/ui/selectOptions";

interface SelectProps {
  options: SelectOptions;
  /** The selected option value, or `null` to show the placeholder. */
  value: string | null;
  onValueChange: (value: string | null) => void;
  placeholder?: string;
  disabled?: boolean;
  /** Id for the trigger so a visible `<label htmlFor>` can name it. */
  id?: string;
  "aria-label"?: string;
  "aria-labelledby"?: string;
  "aria-describedby"?: string;
  /** Classes for the trigger; merged over the DaisyUI field styles. */
  className?: string;
  emptyMessage?: string;
}

function SelectItem({ option }: { option: SelectOption }) {
  return (
    <SelectPrimitive.Item value={option.value} className={ITEM_CLASS}>
      <SelectPrimitive.ItemIndicator className="col-start-1 flex items-center">
        <Check className="size-4" aria-hidden="true" />
      </SelectPrimitive.ItemIndicator>
      <SelectPrimitive.ItemText className="col-start-2 truncate">
        {option.label}
      </SelectPrimitive.ItemText>
    </SelectPrimitive.Item>
  );
}

/**
 * A single-choice dropdown without text search. Use `Combobox` when the list is long enough
 * that users need to filter it.
 */
export function Select({
  options,
  value,
  onValueChange,
  placeholder = "Select…",
  disabled = false,
  id,
  "aria-label": ariaLabel,
  "aria-labelledby": ariaLabelledBy,
  "aria-describedby": ariaDescribedBy,
  className,
  emptyMessage = "No options",
}: SelectProps) {
  const labels = useMemo(
    () => new Map(flattenOptions(options).map((option) => [option.value, option.label])),
    [options],
  );
  // An unknown value renders the placeholder rather than a raw id.
  const selected = value !== null && labels.has(value) ? value : null;
  // Inside a modal dialog the body is inert, so the list must render within the dialog.
  const portalContainer = usePortalContainer();

  return (
    <SelectPrimitive.Root<string>
      value={selected}
      onValueChange={(next) => onValueChange(next)}
      disabled={disabled}
      // Like the searchable combobox, leave the page scrollable while the list is open.
      modal={false}
    >
      <SelectPrimitive.Trigger
        id={id}
        aria-label={ariaLabel}
        aria-labelledby={ariaLabelledBy}
        aria-describedby={ariaDescribedBy}
        className={twMerge(
          CONTROL_CLASS,
          TRIGGER_GROUP_CLASS,
          "cursor-pointer justify-between gap-2 text-left data-[disabled]:cursor-not-allowed data-[disabled]:text-base-content/40",
          className,
        )}
      >
        <SelectPrimitive.Value
          className="min-w-0 flex-1 truncate data-[placeholder]:text-base-content/50"
          placeholder={placeholder}
        >
          {(current: string | null) => (current === null ? placeholder : labels.get(current))}
        </SelectPrimitive.Value>
        <SelectPrimitive.Icon className="flex shrink-0 text-base-content/50">
          <ChevronDown className={CHEVRON_CLASS} aria-hidden="true" />
        </SelectPrimitive.Icon>
      </SelectPrimitive.Trigger>
      <SelectPrimitive.Portal container={portalContainer ?? undefined}>
        <SelectPrimitive.Positioner
          className="z-[1300] outline-none"
          sideOffset={4}
          alignItemWithTrigger={false}
        >
          <SelectPrimitive.Popup className={POPUP_CLASS}>
            <SelectPrimitive.List className={LIST_CLASS}>
              {options.length === 0 ? (
                <div className={MESSAGE_CLASS}>{emptyMessage}</div>
              ) : isOptionGroups(options) ? (
                options.map((group) => (
                  <SelectPrimitive.Group key={group.label}>
                    <SelectPrimitive.GroupLabel className={GROUP_LABEL_CLASS}>
                      {group.label}
                    </SelectPrimitive.GroupLabel>
                    {group.options.map((option) => (
                      <SelectItem key={option.value} option={option} />
                    ))}
                  </SelectPrimitive.Group>
                ))
              ) : (
                options.map((option) => <SelectItem key={option.value} option={option} />)
              )}
            </SelectPrimitive.List>
          </SelectPrimitive.Popup>
        </SelectPrimitive.Positioner>
      </SelectPrimitive.Portal>
    </SelectPrimitive.Root>
  );
}
