import { Check, Copy, type LucideIcon } from "lucide-react";

import { IconSwap } from "@/components/ui/IconSwap";

interface CopyFeedbackIconProps {
  copied: boolean;
  /** The icon shown before copying. */
  icon?: LucideIcon;
  /**
   * Color of the check. Use `current` on a filled button, where the success color would not
   * contrast with the fill.
   */
  tone?: "success" | "current";
  /** Marks the icon for the labeled-button optical spacing in `globals.css`. */
  "data-icon"?: "inline-start" | "inline-end";
  className?: string;
}

/** Decorative copy icon that swaps to a check with a quick scale and fade. */
export function CopyFeedbackIcon({
  copied,
  icon: IdleIcon = Copy,
  tone = "success",
  "data-icon": dataIcon,
  className = "",
}: CopyFeedbackIconProps) {
  return (
    <span
      data-icon={dataIcon}
      aria-hidden="true"
      className={`relative inline-flex items-center justify-center ${className}`}
    >
      <IconSwap state={copied ? "copied" : "idle"}>
        {copied ? (
          <Check className={tone === "success" ? "size-full text-success" : "size-full"} />
        ) : (
          <IdleIcon className="size-full" />
        )}
      </IconSwap>
    </span>
  );
}
