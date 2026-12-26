import { cloneElement, useId, useState, type ReactElement } from "react";

import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/Tooltip";

interface DisabledReasonProps {
  /** Why the control is disabled; null renders the control alone. */
  reason: string | null;
  /** The control, which the caller disables. */
  children: ReactElement<{ "aria-describedby"?: string }>;
}

/**
 * Tells why a button is disabled. DaisyUI gives a disabled `.btn` no pointer events and the
 * browser gives it no focus, so its own `title` never shows; the wrapper takes the pointer, the
 * keyboard focus, and a tap instead.
 */
export function DisabledReason({ reason, children }: DisabledReasonProps) {
  const reasonId = useId();
  const [open, setOpen] = useState(false);
  if (reason === null) return children;
  return (
    <Tooltip open={open} onOpenChange={setOpen}>
      <TooltipTrigger asChild>
        <span
          role="group"
          tabIndex={0}
          className="inline-flex shrink-0 cursor-not-allowed rounded-[var(--radius-field)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-base-content"
          onClick={(event) => {
            // Radix closes on a click; a touch screen has nothing else to open it with. Inside a
            // clickable card, the click must not select the card either.
            event.preventDefault();
            event.stopPropagation();
            setOpen(true);
          }}
        >
          {cloneElement(children, { "aria-describedby": reasonId })}
          <span id={reasonId} className="sr-only">
            {reason}
          </span>
        </span>
      </TooltipTrigger>
      <TooltipContent>{reason}</TooltipContent>
    </Tooltip>
  );
}
