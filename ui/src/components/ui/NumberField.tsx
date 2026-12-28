import { NumberField as NumberFieldPrimitive } from "@base-ui/react/number-field";
import type { BaseUIEvent } from "@base-ui/react/types";
import type {
  ClipboardEvent,
  FocusEvent,
  ChangeEvent,
  KeyboardEvent,
  MouseEvent,
  PointerEvent,
  ReactNode,
  Ref,
} from "react";
import { useCallback, useEffect, useId, useRef, useState } from "react";

import { Minus, Plus } from "lucide-react";
import { twMerge } from "tailwind-merge";

type NumberFieldSize = "xs" | "sm" | "md";

export interface NumberFieldProps {
  /** Current number; `null` shows an empty field. */
  value: number | null;
  /** Called for every parseable edit, step, and clear (`null`), before blur. */
  onValueChange: (value: number | null) => void;
  id?: string;
  min?: number;
  max?: number;
  /** Arrow keys and stepper buttons move by this; `"any"` steps by 1 without step validation. */
  step?: number | "any";
  /** Step while Alt is held. */
  smallStep?: number;
  /** Step while Shift is held. */
  largeStep?: number;
  /** Let typed text leave `min`/`max` so the caller can report it; steps still clamp. */
  allowOutOfRange?: boolean;
  format?: Intl.NumberFormatOptions;
  disabled?: boolean;
  size?: NumberFieldSize;
  /** Show the decrement and increment buttons. */
  steppers?: boolean;
  /** Visible label that also scrubs the value when dragged horizontally. */
  scrubLabel?: ReactNode;
  /** Hint shown while the field is empty, e.g. the value an empty field falls back to. */
  placeholder?: string;
  /** Receives the input element, e.g. a form library's ref so it can focus the field. */
  inputRef?: Ref<HTMLInputElement>;
  "aria-label"?: string;
  "aria-labelledby"?: string;
  "aria-invalid"?: boolean;
  "aria-describedby"?: string;
  onKeyDown?: (event: KeyboardEvent<HTMLInputElement>) => void;
  /** Classes for the field box, e.g. a width. */
  className?: string;
}

// Literal class names keep the daisyUI input size classes visible to Tailwind's scanner.
const SIZE_CLASS: Record<NumberFieldSize, string> = {
  xs: "input-xs",
  sm: "input-sm",
  md: "input-md",
};

const ICON_SIZE: Record<NumberFieldSize, number> = { xs: 12, sm: 14, md: 16 };

const STEPPER_CLASS = [
  "flex h-full shrink-0 cursor-pointer items-center justify-center px-1.5",
  "text-base-content/60 transition-colors hover:bg-base-content/5 hover:text-base-content",
  "disabled:cursor-not-allowed disabled:text-base-content/30 disabled:hover:bg-transparent",
].join(" ");

const EXPONENT_RE = /e/i;
const STEP_KEYS = new Set(["ArrowUp", "ArrowDown", "Home", "End"]);

function localeDecimal(): string {
  return (
    new Intl.NumberFormat().formatToParts(1.5).find((part) => part.type === "decimal")?.value ?? "."
  );
}

/**
 * The number written as a plain decimal or in scientific notation (`1e-3`, `1E3`, `-2.5e-6`),
 * or null while it is incomplete (`1e`, `1e-`). Accepts the locale's decimal separator as well
 * as `.`; group separators are not accepted.
 */
function parseScientific(text: string): number | null {
  const normalized = text
    .trim()
    .replace(localeDecimal(), ".")
    .replace(/^\u2212/, "-");
  if (!/^[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i.test(normalized)) return null;
  const value = Number(normalized);
  return Number.isFinite(value) ? value : null;
}

type InputKeyEvent = BaseUIEvent<KeyboardEvent<HTMLInputElement>>;

/**
 * Number input with keyboard stepping (Arrow keys; Shift and Alt for large and small steps,
 * Home and End for the bounds), optional stepper buttons, and an optional scrub label. It
 * renders a daisyUI `.input` box, so it lines up with inputs, selects, and buttons of the
 * same size step.
 *
 * Base UI's field accepts only the characters its number format renders, which excludes the
 * exponent of scientific notation. While the text holds an exponent, this wrapper owns the
 * text, parsing, and stepping, and hands back to Base UI by remounting it on the committed
 * value, since Base UI's own text state is stale by then.
 */
export function NumberField({
  value,
  onValueChange,
  id,
  min,
  max,
  step = 1,
  smallStep,
  largeStep,
  allowOutOfRange = false,
  format,
  disabled = false,
  size = "md",
  steppers = true,
  scrubLabel,
  placeholder,
  inputRef: externalInputRef,
  "aria-label": ariaLabel,
  "aria-labelledby": ariaLabelledBy,
  "aria-invalid": ariaInvalid,
  "aria-describedby": ariaDescribedBy,
  onKeyDown,
  className,
}: NumberFieldProps) {
  const generatedId = useId();
  const inputId = id ?? generatedId;
  const iconSize = ICON_SIZE[size];
  const inputRef = useRef<HTMLInputElement>(null);
  /** Points the internal ref and the caller's `inputRef` at the current input element. */
  const setInputRef = useCallback(
    (node: HTMLInputElement | null) => {
      inputRef.current = node;
      if (typeof externalInputRef === "function") externalInputRef(node);
      else if (externalInputRef) externalInputRef.current = node;
    },
    [externalInputRef],
  );
  // Text that holds an exponent, which this wrapper owns while it is set.
  const [draft, setDraft] = useState<string | null>(null);
  // Bumped to remount Base UI on the committed value after a draft.
  const [generation, setGeneration] = useState(0);
  const refocusRef = useRef(false);
  // Whether the text was edited since the field gained focus.
  const editedRef = useRef(false);

  useEffect(() => {
    const input = inputRef.current;
    if (!refocusRef.current || !input) return;
    refocusRef.current = false;
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  }, [generation]);

  const clamp = (next: number) =>
    Math.min(max ?? Number.POSITIVE_INFINITY, Math.max(min ?? Number.NEGATIVE_INFINITY, next));

  const leaveDraft = (refocus: boolean) => {
    setDraft(null);
    setGeneration((current) => current + 1);
    refocusRef.current = refocus;
  };

  const updateDraft = (text: string) => {
    editedRef.current = true;
    setDraft(text);
    const parsed = parseScientific(text);
    if (parsed !== null) onValueChange(allowOutOfRange ? parsed : clamp(parsed));
  };

  // Steps always clamp, as Base UI's do.
  const stepDraft = (
    direction: 1 | -1,
    modifiers: { shiftKey: boolean; altKey: boolean },
    toBound?: number,
  ) => {
    const base = (draft !== null ? parseScientific(draft) : null) ?? value ?? 0;
    const amount = modifiers.shiftKey
      ? (largeStep ?? 10)
      : modifiers.altKey
        ? (smallStep ?? 0.1)
        : step === "any"
          ? 1
          : step;
    onValueChange(clamp(toBound ?? base + direction * amount));
    leaveDraft(true);
  };

  const handleKeyDown = (event: InputKeyEvent) => {
    onKeyDown?.(event);
    // The caller's handler may have committed by blurring (Enter); the blur did the rest.
    if (event.defaultPrevented || document.activeElement !== event.currentTarget) return;
    if (event.ctrlKey || event.metaKey) return;
    if (draft === null) {
      // Base UI blocks keys its format does not render; let the exponent through.
      if (EXPONENT_RE.test(event.key) && event.key.length === 1) event.preventBaseUIHandler();
      return;
    }
    if (STEP_KEYS.has(event.key)) {
      event.preventBaseUIHandler();
      event.preventDefault();
      if (event.key === "Home") {
        if (min !== undefined) stepDraft(-1, event, min);
      } else if (event.key === "End") {
        if (max !== undefined) stepDraft(1, event, max);
      } else {
        stepDraft(event.key === "ArrowUp" ? 1 : -1, event);
      }
      return;
    }
    event.preventBaseUIHandler();
    if (event.key === "Enter") leaveDraft(true);
  };

  const handleChange = (event: BaseUIEvent<ChangeEvent<HTMLInputElement>>) => {
    editedRef.current = true;
    const text = event.currentTarget.value;
    if (EXPONENT_RE.test(text)) {
      event.preventBaseUIHandler();
      updateDraft(text);
    } else if (draft !== null) {
      // The exponent was deleted; Base UI takes the plain number back from this text.
      setDraft(null);
    }
  };

  const handlePaste = (event: BaseUIEvent<ClipboardEvent<HTMLInputElement>>) => {
    editedRef.current = true;
    const pasted = event.clipboardData.getData("text/plain");
    // Base UI's text is stale during a draft, so every paste into one is handled here.
    if (draft === null && !EXPONENT_RE.test(pasted)) return;
    event.preventBaseUIHandler();
    event.preventDefault();
    const input = event.currentTarget;
    const start = input.selectionStart ?? input.value.length;
    const end = input.selectionEnd ?? input.value.length;
    const next = input.value.slice(0, start) + pasted + input.value.slice(end);
    if (EXPONENT_RE.test(next)) {
      updateDraft(next);
      return;
    }
    // The paste removed the exponent: commit the plain number and hand back to Base UI.
    const parsed = next.trim() === "" ? null : parseScientific(next);
    if (parsed === null && next.trim() !== "") return;
    onValueChange(parsed === null || allowOutOfRange ? parsed : clamp(parsed));
    leaveDraft(true);
  };

  const handleBlur = (event: BaseUIEvent<FocusEvent<HTMLInputElement>>) => {
    if (draft !== null) {
      // Base UI would commit its stale text; the draft's value was reported while typing.
      event.preventBaseUIHandler();
      leaveDraft(false);
    } else if (!editedRef.current) {
      // Untouched text is the formatted value. Base UI re-parses it on blur when the format
      // rounds, which would report a rounded value; keep the exact one instead.
      event.preventBaseUIHandler();
    }
    editedRef.current = false;
  };

  const stepperHandlers = (direction: 1 | -1) =>
    draft === null
      ? {}
      : {
          onPointerDown: (event: BaseUIEvent<PointerEvent<HTMLButtonElement>>) => {
            event.preventBaseUIHandler();
            // Keep focus in the input; the click below does the step.
            event.preventDefault();
          },
          onClick: (event: BaseUIEvent<MouseEvent<HTMLButtonElement>>) => {
            event.preventBaseUIHandler();
            stepDraft(direction, event);
          },
        };

  return (
    <NumberFieldPrimitive.Root
      key={generation}
      id={inputId}
      value={value}
      onValueChange={onValueChange}
      min={min}
      max={max}
      step={step}
      smallStep={smallStep}
      largeStep={largeStep}
      allowOutOfRange={allowOutOfRange}
      format={format}
      disabled={disabled}
      className={twMerge("flex min-w-0 flex-col gap-1", className)}
    >
      {scrubLabel != null && (
        <NumberFieldPrimitive.ScrubArea className="w-fit cursor-ew-resize select-none">
          <label htmlFor={inputId} className="cursor-ew-resize text-xs text-base-content/70">
            {scrubLabel}
          </label>
        </NumberFieldPrimitive.ScrubArea>
      )}
      <NumberFieldPrimitive.Group
        className={twMerge(
          "input w-full gap-0 overflow-hidden px-0",
          SIZE_CLASS[size],
          ariaInvalid ? "input-error" : "",
        )}
      >
        <NumberFieldPrimitive.Input
          ref={setInputRef}
          placeholder={placeholder}
          {...(draft !== null ? { value: draft } : {})}
          aria-label={ariaLabel}
          aria-labelledby={ariaLabelledBy}
          aria-invalid={ariaInvalid}
          aria-describedby={ariaDescribedBy}
          onFocus={() => {
            editedRef.current = false;
          }}
          onKeyDown={handleKeyDown}
          onChange={handleChange}
          onPaste={handlePaste}
          onBlur={handleBlur}
          className="min-w-0 flex-1 px-2 font-mono tabular-nums"
        />
        {steppers && (
          <>
            <NumberFieldPrimitive.Decrement
              className={twMerge(STEPPER_CLASS, "border-l border-base-content/10")}
              {...stepperHandlers(-1)}
            >
              <Minus size={iconSize} aria-hidden="true" />
            </NumberFieldPrimitive.Decrement>
            <NumberFieldPrimitive.Increment className={STEPPER_CLASS} {...stepperHandlers(1)}>
              <Plus size={iconSize} aria-hidden="true" />
            </NumberFieldPrimitive.Increment>
          </>
        )}
      </NumberFieldPrimitive.Group>
    </NumberFieldPrimitive.Root>
  );
}
