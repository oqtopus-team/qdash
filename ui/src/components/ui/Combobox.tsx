import { Combobox as ComboboxPrimitive } from "@base-ui/react/combobox";
import { Check, ChevronDown, X } from "lucide-react";
import { useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { twMerge } from "tailwind-merge";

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
  isSameOption,
  toBaseUiItems,
  type BaseUiOptionGroup,
  type SelectOption,
  type SelectOptions,
} from "@/components/ui/selectOptions";

interface ComboboxBaseProps {
  options: SelectOptions;
  placeholder?: string;
  disabled?: boolean;
  /** Shows a loading message in the popup instead of the options. */
  loading?: boolean;
  /** Id for the text input so a visible `<label htmlFor>` can name it. */
  id?: string;
  "aria-label"?: string;
  "aria-labelledby"?: string;
  /** Classes for the field; merged over the DaisyUI field styles. */
  className?: string;
  /** Inline field styles, for values only known at runtime such as a chart series color. */
  style?: CSSProperties;
  emptyMessage?: string;
}

interface ComboboxProps extends ComboboxBaseProps {
  /** The selected option value, or `null` to show the placeholder. */
  value: string | null;
  onValueChange: (value: string | null) => void;
  /** Shows a button that clears the selection. */
  clearable?: boolean;
}

interface MultiComboboxProps extends ComboboxBaseProps {
  value: readonly string[];
  onValueChange: (value: string[]) => void;
}

const ICON_BUTTON_CLASS =
  "flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-[var(--radius-field)] text-base-content/50 hover:text-base-content focus-visible:outline-2 focus-visible:outline-primary data-[disabled]:cursor-not-allowed";

const INPUT_CLASS =
  "min-w-12 flex-1 bg-transparent text-sm text-base-content outline-none placeholder:text-base-content/50 disabled:cursor-not-allowed";

function useOptionLookup(options: SelectOptions) {
  return useMemo(
    () => new Map(flattenOptions(options).map((option) => [option.value, option])),
    [options],
  );
}

/**
 * The option for a selected value. A value missing from `options`, for example while they load
 * or after they are filtered, stays selected under its raw value so it is neither hidden nor
 * dropped from the next change. An empty string is no selection unless an option uses it.
 */
function optionFor(lookup: ReadonlyMap<string, SelectOption>, value: string): SelectOption | null {
  return lookup.get(value) ?? (value === "" ? null : { value, label: value });
}

function OptionItem({ option }: { option: SelectOption }) {
  return (
    <ComboboxPrimitive.Item value={option} className={ITEM_CLASS}>
      <ComboboxPrimitive.ItemIndicator className="col-start-1 flex items-center">
        <Check className="size-4" aria-hidden="true" />
      </ComboboxPrimitive.ItemIndicator>
      <span className="col-start-2 truncate">{option.label}</span>
    </ComboboxPrimitive.Item>
  );
}

function renderEntry(entry: SelectOption | BaseUiOptionGroup): ReactNode {
  if ("items" in entry) {
    return (
      <ComboboxPrimitive.Group key={entry.label} items={entry.items}>
        <ComboboxPrimitive.GroupLabel className={GROUP_LABEL_CLASS}>
          {entry.label}
        </ComboboxPrimitive.GroupLabel>
        <ComboboxPrimitive.Collection>
          {(option: SelectOption) => <OptionItem key={option.value} option={option} />}
        </ComboboxPrimitive.Collection>
      </ComboboxPrimitive.Group>
    );
  }
  return <OptionItem key={entry.value} option={entry} />;
}

function ComboboxPopup({ loading, emptyMessage }: { loading: boolean; emptyMessage: string }) {
  return (
    <ComboboxPrimitive.Portal>
      <ComboboxPrimitive.Positioner className="z-[1300] outline-none" sideOffset={4}>
        <ComboboxPrimitive.Popup className={POPUP_CLASS}>
          {loading ? (
            <div className={MESSAGE_CLASS}>Loading…</div>
          ) : (
            <>
              <ComboboxPrimitive.Empty className={`${MESSAGE_CLASS} empty:hidden`}>
                {emptyMessage}
              </ComboboxPrimitive.Empty>
              <ComboboxPrimitive.List className={`${LIST_CLASS} data-[empty]:hidden`}>
                {renderEntry}
              </ComboboxPrimitive.List>
            </>
          )}
        </ComboboxPrimitive.Popup>
      </ComboboxPrimitive.Positioner>
    </ComboboxPrimitive.Portal>
  );
}

function OpenButton() {
  return (
    <ComboboxPrimitive.Trigger
      className={`${ICON_BUTTON_CLASS} ${TRIGGER_GROUP_CLASS}`}
      aria-label="Show options"
    >
      <ChevronDown className={CHEVRON_CLASS} aria-hidden="true" />
    </ComboboxPrimitive.Trigger>
  );
}

/**
 * A single-choice dropdown whose options can be filtered by typing. Pass grouped options to
 * render section headings.
 */
export function Combobox({
  options,
  value,
  onValueChange,
  clearable = false,
  placeholder = "Select…",
  disabled = false,
  loading = false,
  id,
  "aria-label": ariaLabel,
  "aria-labelledby": ariaLabelledBy,
  className,
  style,
  emptyMessage = "No options",
}: ComboboxProps) {
  const lookup = useOptionLookup(options);
  const items = useMemo(() => toBaseUiItems(options), [options]);
  const selected = value === null ? null : optionFor(lookup, value);
  const selectedLabel = selected?.label ?? "";

  // The input text is controlled so it can fall back to the selected label: after the parent
  // changes the value, and when the user abandons a query (popup close or blur).
  const [inputValue, setInputValue] = useState(selectedLabel);
  const [open, setOpen] = useState(false);
  // Track the option identity as well as its label: two options may share a label.
  const selectionKey = JSON.stringify([selected?.value ?? null, selectedLabel]);
  const [seenSelectionKey, setSeenSelectionKey] = useState(selectionKey);
  if (selectionKey !== seenSelectionKey) {
    setSeenSelectionKey(selectionKey);
    setInputValue(selectedLabel);
  }

  return (
    <ComboboxPrimitive.Root<SelectOption>
      items={items}
      value={selected}
      inputValue={inputValue}
      onInputValueChange={setInputValue}
      onOpenChange={(nextOpen) => {
        setOpen(nextOpen);
        if (!nextOpen) setInputValue(selectedLabel);
      }}
      onValueChange={(next) => {
        // Deleting the input text asks Base UI to clear the value. Without `clearable`, keep
        // the selection; closing the popup restores its label.
        if (next === null && !clearable) return;
        onValueChange(next?.value ?? null);
      }}
      isItemEqualToValue={isSameOption}
      disabled={disabled}
    >
      <ComboboxPrimitive.InputGroup
        className={twMerge(
          CONTROL_CLASS,
          "gap-1 pr-2",
          disabled && "cursor-not-allowed",
          className,
        )}
        style={style}
      >
        <ComboboxPrimitive.Input
          id={id}
          aria-label={ariaLabel}
          aria-labelledby={ariaLabelledBy}
          placeholder={placeholder}
          className={twMerge(INPUT_CLASS, "truncate")}
          // Deleting all text leaves the popup closed, so no close event restores the label.
          onBlur={() => {
            if (!open) setInputValue(selectedLabel);
          }}
        />
        {clearable && selected && (
          <ComboboxPrimitive.Clear className={ICON_BUTTON_CLASS} aria-label="Clear selection">
            <X className="size-4" aria-hidden="true" />
          </ComboboxPrimitive.Clear>
        )}
        <OpenButton />
      </ComboboxPrimitive.InputGroup>
      <ComboboxPopup loading={loading} emptyMessage={emptyMessage} />
    </ComboboxPrimitive.Root>
  );
}

/**
 * A multiple-choice dropdown that shows each selection as a removable chip. Backspace in the
 * empty input removes the last chip.
 */
export function MultiCombobox({
  options,
  value,
  onValueChange,
  placeholder = "Select…",
  disabled = false,
  loading = false,
  id,
  "aria-label": ariaLabel,
  "aria-labelledby": ariaLabelledBy,
  className,
  style,
  emptyMessage = "No options",
}: MultiComboboxProps) {
  const lookup = useOptionLookup(options);
  const items = useMemo(() => toBaseUiItems(options), [options]);
  const selected = useMemo(
    () =>
      value.flatMap((entry) => {
        const option = optionFor(lookup, entry);
        return option ? [option] : [];
      }),
    [lookup, value],
  );

  // The search text is controlled so a selection replaced by the parent (for example a reset)
  // also drops a stale query. A value this component emitted itself keeps the query, since
  // Base UI already manages it around item presses.
  const valueKey = value.join("\u0000");
  const [inputValue, setInputValue] = useState("");
  const [seenValueKey, setSeenValueKey] = useState(valueKey);
  // One-shot acknowledgement of the value this component last emitted; consumed by the next
  // value change so a later external change back to the same selection still clears.
  const [pendingEmittedKey, setPendingEmittedKey] = useState<string | null>(null);
  if (valueKey !== seenValueKey) {
    setSeenValueKey(valueKey);
    if (valueKey !== pendingEmittedKey) setInputValue("");
    setPendingEmittedKey(null);
  } else if (pendingEmittedKey !== null) {
    // The parent takes a change in the same update that emitted it; this one was rejected.
    setPendingEmittedKey(null);
  }

  return (
    <ComboboxPrimitive.Root<SelectOption, true>
      multiple
      inputValue={inputValue}
      onInputValueChange={setInputValue}
      items={items}
      value={selected}
      onValueChange={(next) => {
        const nextValue = next.map((option) => option.value);
        setPendingEmittedKey(nextValue.join("\u0000"));
        onValueChange(nextValue);
      }}
      isItemEqualToValue={isSameOption}
      disabled={disabled}
    >
      <ComboboxPrimitive.InputGroup
        className={twMerge(
          CONTROL_CLASS,
          // A multi-select grows with its chips; a single row keeps the field height.
          "h-auto min-h-[calc(var(--size-field,0.25rem)*10)] gap-1 py-1 pr-2",
          disabled && "cursor-not-allowed",
          className,
        )}
        style={style}
      >
        <ComboboxPrimitive.Chips className="flex min-w-0 flex-1 flex-wrap items-center gap-1">
          {selected.map((option) => (
            <ComboboxPrimitive.Chip
              key={option.value}
              className="badge gap-1 border-base-300 bg-base-200 pr-1 text-base-content outline-none focus-within:border-primary data-[highlighted]:border-primary"
            >
              <span className="truncate">{option.label}</span>
              <ComboboxPrimitive.ChipRemove
                className="flex size-4 cursor-pointer items-center justify-center rounded-full text-base-content/60 hover:bg-error/20 hover:text-error"
                aria-label={`Remove ${option.label}`}
              >
                <X className="size-3" aria-hidden="true" />
              </ComboboxPrimitive.ChipRemove>
            </ComboboxPrimitive.Chip>
          ))}
          <ComboboxPrimitive.Input
            id={id}
            aria-label={ariaLabel}
            aria-labelledby={ariaLabelledBy}
            placeholder={selected.length > 0 ? "" : placeholder}
            className={INPUT_CLASS}
          />
        </ComboboxPrimitive.Chips>
        <OpenButton />
      </ComboboxPrimitive.InputGroup>
      <ComboboxPopup loading={loading} emptyMessage={emptyMessage} />
    </ComboboxPrimitive.Root>
  );
}
