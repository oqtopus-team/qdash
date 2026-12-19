import { Check, Copy, type LucideIcon } from "lucide-react";
import { AnimatePresence, LazyMotion, domAnimation, m, type Transition } from "motion/react";

// Short enough to feel like a press response; the app's `MotionConfig reducedMotion="user"`
// turns the scale off for reduced-motion users.
const SWAP_TRANSITION: Transition = { duration: 0.14, ease: [0.22, 1, 0.36, 1] };

interface CopyFeedbackIconProps {
  copied: boolean;
  /** The icon shown before copying. */
  icon?: LucideIcon;
  /** Marks the icon for the labeled-button optical spacing in `globals.css`. */
  "data-icon"?: "inline-start" | "inline-end";
  className?: string;
}

/** Decorative copy icon that swaps to a success check with a quick scale and fade. */
export function CopyFeedbackIcon({
  copied,
  icon: IdleIcon = Copy,
  "data-icon": dataIcon,
  className = "",
}: CopyFeedbackIconProps) {
  return (
    <span
      data-icon={dataIcon}
      aria-hidden="true"
      className={`relative inline-flex items-center justify-center ${className}`}
    >
      <LazyMotion features={domAnimation}>
        <AnimatePresence mode="popLayout" initial={false}>
          <m.span
            key={copied ? "copied" : "idle"}
            data-state={copied ? "copied" : "idle"}
            className="inline-flex size-full items-center justify-center"
            initial={{ opacity: 0, scale: 0.5 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.5 }}
            transition={SWAP_TRANSITION}
          >
            {copied ? (
              <Check className="size-full text-success" />
            ) : (
              <IdleIcon className="size-full" />
            )}
          </m.span>
        </AnimatePresence>
      </LazyMotion>
    </span>
  );
}
