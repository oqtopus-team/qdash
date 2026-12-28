/** One choice in a `Select` or `Combobox`. */
export interface SelectOption {
  value: string;
  label: string;
}

/** A labeled section of options rendered under a group heading. */
export interface SelectOptionGroup {
  label: string;
  options: readonly SelectOption[];
}

/** Flat options, or options split into labeled groups. */
export type SelectOptions = readonly SelectOption[] | readonly SelectOptionGroup[];

/** The group shape Base UI expects: the members live under `items`. */
export interface BaseUiOptionGroup {
  label: string;
  items: readonly SelectOption[];
}

export function isOptionGroups(options: SelectOptions): options is readonly SelectOptionGroup[] {
  return options.length > 0 && "options" in options[0];
}

export function flattenOptions(options: SelectOptions): readonly SelectOption[] {
  return isOptionGroups(options) ? options.flatMap((group) => group.options) : options;
}

export function toBaseUiItems(
  options: SelectOptions,
): readonly SelectOption[] | readonly BaseUiOptionGroup[] {
  return isOptionGroups(options)
    ? options.map((group) => ({ label: group.label, items: group.options }))
    : options;
}

export function isSameOption(item: SelectOption, value: SelectOption): boolean {
  return item.value === value.value;
}

// The popup may grow past the control to fit long labels, but stays within the viewport. Its motion
// follows the Radix floating panels in `globals.css`: it grows from the trigger with a 4px nudge
// off its side, and leaves faster than it arrives.
export const POPUP_CLASS =
  "min-w-[var(--anchor-width)] w-max max-w-[min(28rem,var(--available-width))] origin-[var(--transform-origin)] rounded-[var(--radius-box)] border border-base-300 bg-base-100 text-sm text-base-content shadow-lg outline-none transition-[opacity,scale,translate] duration-150 ease-out-snappy data-[side=bottom]:[--popup-nudge:0_-4px] data-[side=left]:[--popup-nudge:4px_0] data-[side=right]:[--popup-nudge:-4px_0] data-[side=top]:[--popup-nudge:0_4px] data-[ending-style]:[translate:var(--popup-nudge,none)] data-[ending-style]:scale-95 data-[ending-style]:opacity-0 data-[ending-style]:duration-100 data-[ending-style]:ease-in-exit data-[starting-style]:[translate:var(--popup-nudge,none)] data-[starting-style]:scale-95 data-[starting-style]:opacity-0 motion-reduce:transition-none";

/** Put on the element Base UI marks with `data-popup-open`, so `CHEVRON_CLASS` can follow it. */
export const TRIGGER_GROUP_CLASS = "group/select-trigger";

export const CHEVRON_CLASS =
  "size-4 transition-transform duration-150 ease-out group-data-[popup-open]/select-trigger:rotate-180 motion-reduce:transition-none";

export const LIST_CLASS =
  "max-h-[min(20rem,var(--available-height))] overflow-y-auto overscroll-contain p-1 outline-none scroll-py-1";

export const ITEM_CLASS =
  "grid cursor-pointer grid-cols-[1rem_1fr] items-center gap-2 rounded-[var(--radius-field)] px-2 py-2 outline-none select-none data-[highlighted]:bg-base-200 data-[selected]:text-primary data-[disabled]:cursor-not-allowed data-[disabled]:opacity-50";

export const GROUP_LABEL_CLASS = "px-2 pt-2 pb-1 text-xs text-base-content/60 select-none";

export const MESSAGE_CLASS = "px-3 py-2 text-sm text-base-content/60";

// Shares DaisyUI's `.input` sizing, border, and radius so the control lines up with
// buttons and inputs in the same row.
export const CONTROL_CLASS = "input w-full text-sm text-base-content";
