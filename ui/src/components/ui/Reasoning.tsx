/**
 * Collapsible "reasoning" block: a trigger row and content that animates its
 * height open and closed, and that opens by itself while something streams
 * into it and closes again when the stream ends.
 *
 * Adapted from prompt-kit's Reasoning (https://www.prompt-kit.com, MIT). The
 * markdown option was dropped; callers render their own content.
 */

import {
  createContext,
  useContext,
  useEffect,
  useState,
  type ButtonHTMLAttributes,
  type ReactNode,
} from "react";
import { ChevronRight } from "lucide-react";
import {
  LazyMotion,
  domAnimation,
  m,
  type HTMLMotionProps,
  type Transition,
  type Variants,
} from "motion/react";
import { twMerge } from "tailwind-merge";

type ReasoningContextValue = { isOpen: boolean; setOpen: (open: boolean) => void };

const ReasoningContext = createContext<ReasoningContextValue | null>(null);

function useReasoning(): ReasoningContextValue {
  const ctx = useContext(ReasoningContext);
  if (!ctx) throw new Error("ReasoningTrigger and ReasoningContent must be inside Reasoning");
  return ctx;
}

export interface ReasoningProps {
  children: ReactNode;
  className?: string;
  /** Controlled open state; omit to let the block manage itself. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** While true the block is held open; when it turns false the block closes. */
  isStreaming?: boolean;
  /** Initial state when uncontrolled and not streaming. */
  defaultOpen?: boolean;
}

export function Reasoning({
  children,
  className,
  open,
  onOpenChange,
  isStreaming = false,
  defaultOpen = false,
}: ReasoningProps) {
  const [internalOpen, setInternalOpen] = useState(defaultOpen);
  const [autoOpened, setAutoOpened] = useState(false);
  const controlled = open !== undefined;
  const isOpen = controlled ? open : internalOpen;

  const setOpen = (next: boolean) => {
    if (!controlled) setInternalOpen(next);
    onOpenChange?.(next);
  };

  useEffect(() => {
    if (isStreaming && !autoOpened) {
      if (!controlled) setInternalOpen(true);
      setAutoOpened(true);
    }
    if (!isStreaming && autoOpened) {
      if (!controlled) setInternalOpen(false);
      setAutoOpened(false);
    }
  }, [isStreaming, autoOpened, controlled]);

  return (
    <ReasoningContext.Provider value={{ isOpen, setOpen }}>
      <div className={className}>{children}</div>
    </ReasoningContext.Provider>
  );
}

export type ReasoningTriggerProps = Omit<ButtonHTMLAttributes<HTMLButtonElement>, "onClick"> & {
  children: ReactNode;
  className?: string;
  /** Hide the chevron, e.g. while the block is held open by streaming. */
  hideChevron?: boolean;
};

export function ReasoningTrigger({
  children,
  className,
  hideChevron = false,
  ...props
}: ReasoningTriggerProps) {
  const { isOpen, setOpen } = useReasoning();
  return (
    <button
      type="button"
      className={twMerge("flex cursor-pointer items-center gap-2 text-left", className)}
      onClick={() => setOpen(!isOpen)}
      aria-expanded={isOpen}
      {...props}
    >
      {children}
      {!hideChevron && (
        <ChevronRight
          className={twMerge(
            "w-3 h-3 shrink-0 text-base-content/30 transition-transform",
            isOpen ? "rotate-90" : "",
          )}
        />
      )}
    </button>
  );
}

// Props the content element owns: its animation, and the gesture and animation handlers
// whose motion signatures differ from React's DOM ones.
type MotionOwnedProps =
  | "animate"
  | "initial"
  | "exit"
  | "variants"
  | "transition"
  | "style"
  | "onAnimationStart"
  | "onAnimationComplete"
  | "onDrag"
  | "onDragStart"
  | "onDragEnd";

export type ReasoningContentProps = Omit<HTMLMotionProps<"div">, MotionOwnedProps | "children"> & {
  children: ReactNode;
  className?: string;
  contentClassName?: string;
};

const CONTENT_VARIANTS: Variants = {
  open: { height: "auto", opacity: 1 },
  closed: { height: 0, opacity: 0 },
};

const CONTENT_TRANSITION: Transition = {
  height: { duration: 0.2, ease: [0.2, 0, 0, 1] },
  opacity: { duration: 0.15, ease: "easeOut" },
};

export function ReasoningContent({
  children,
  className,
  contentClassName,
  ...props
}: ReasoningContentProps) {
  const { isOpen } = useReasoning();

  // Height animates to "auto" and stays there once open, so content that streams in keeps
  // growing the block without measuring it. The animation features come from the app's
  // LazyMotion; this one also covers a block rendered on its own.
  return (
    <LazyMotion features={domAnimation}>
      <m.div
        initial={false}
        animate={isOpen ? "open" : "closed"}
        variants={CONTENT_VARIANTS}
        transition={CONTENT_TRANSITION}
        className={twMerge("overflow-hidden", className)}
        aria-hidden={!isOpen}
        {...props}
      >
        <div className={contentClassName}>{children}</div>
      </m.div>
    </LazyMotion>
  );
}
