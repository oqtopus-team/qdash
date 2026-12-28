// Base UI ships PasswordField as a preview API. Keep the preview import in this file so a move to
// the stable export touches only this wrapper.
import { PasswordFieldPreview as PasswordFieldPrimitive } from "@base-ui/react/password-field";
import type { ComponentPropsWithRef, ReactNode } from "react";
import { useId } from "react";

import { Eye, EyeOff } from "lucide-react";
import { twMerge } from "tailwind-merge";

import { IconSwap } from "@/components/ui/IconSwap";

type NativeInputProps = Omit<
  ComponentPropsWithRef<"input">,
  "type" | "className" | "style" | "children" | "size" | "disabled"
>;

export interface PasswordFieldProps extends NativeInputProps {
  /** Whether the value is shown as plain text. Pair with `onVisibleChange` to control it. */
  visible?: boolean;
  /** Initial visibility when uncontrolled. */
  defaultVisible?: boolean;
  /**
   * Called when the toggle is pressed, when submitting the owning form hides the value, and when
   * resetting it restores the initial visibility (`defaultVisible`).
   */
  onVisibleChange?: (visible: boolean) => void;
  /** Disables both the input and the visibility toggle. */
  disabled?: boolean;
  /** Inline prefix label rendered inside the field box and bound to the input. */
  label?: ReactNode;
  /** Classes for the inline prefix label, e.g. a fixed width that aligns stacked fields. */
  labelClassName?: string;
  /** Shows the error style; also sets `aria-invalid` when that prop is not given. */
  invalid?: boolean;
  /**
   * Accessible name of the visibility toggle. It stays the same in both states because the
   * toggle announces its pressed state.
   */
  toggleLabel?: string;
  /** Classes for the field box, e.g. a width. */
  className?: string;
  /** Classes for the input element, e.g. `font-mono`. */
  inputClassName?: string;
}

/**
 * Password or secret input with an accessible show/hide toggle, rendered as a daisyUI `.input`
 * box. Visibility is uncontrolled by default; pass `visible` and `onVisibleChange` when other UI
 * reflects it. Submitting the owning form hides the value again. Input props, including React
 * Hook Form's `register(...)` result, are forwarded to the native input.
 */
export function PasswordField({
  visible,
  defaultVisible,
  onVisibleChange,
  disabled = false,
  label,
  labelClassName,
  invalid,
  toggleLabel = "Show password",
  className,
  inputClassName,
  id,
  "aria-invalid": ariaInvalid,
  ...inputProps
}: PasswordFieldProps) {
  const generatedId = useId();
  const inputId = id ?? generatedId;
  const isInvalid = invalid ?? (ariaInvalid === true || ariaInvalid === "true");

  return (
    <PasswordFieldPrimitive.Root
      id={inputId}
      revealed={visible}
      defaultRevealed={defaultVisible}
      onRevealedChange={(next) => onVisibleChange?.(next)}
      disabled={disabled}
    >
      <PasswordFieldPrimitive.Group
        className={twMerge("input w-full pe-1", isInvalid && "input-error", className)}
      >
        {label != null && (
          <label htmlFor={inputId} className={twMerge("label shrink-0", labelClassName)}>
            {label}
          </label>
        )}
        <PasswordFieldPrimitive.Input
          {...inputProps}
          id={inputId}
          aria-invalid={ariaInvalid ?? invalid}
          className={twMerge("min-w-0 grow", inputClassName)}
        />
        <PasswordFieldPrimitive.Toggle
          aria-label={toggleLabel}
          className="btn btn-ghost btn-sm btn-square shrink-0 text-base-content/60 hover:text-base-content"
        >
          <PasswordFieldPrimitive.ToggleIndicator
            className="relative flex size-4"
            // The render state covers uncontrolled visibility and the reset on form submit.
            render={(props, { revealed }) => (
              <span {...props}>
                <IconSwap state={revealed ? "revealed" : "hidden"}>
                  {revealed ? <EyeOff size={16} /> : <Eye size={16} />}
                </IconSwap>
              </span>
            )}
          />
        </PasswordFieldPrimitive.Toggle>
      </PasswordFieldPrimitive.Group>
    </PasswordFieldPrimitive.Root>
  );
}
