import type { ReactNode } from "react";

import { AnimatePresence, LazyMotion, domAnimation, m, type Transition } from "motion/react";

// Short enough to feel like a press response; the app's `MotionConfig reducedMotion="user"`
// turns the scale off for reduced-motion users.
const SWAP_TRANSITION: Transition = { duration: 0.14, ease: [0.22, 1, 0.36, 1] };

interface IconSwapProps {
  /** Names the current content; a change swaps it. Exposed as `data-state`. */
  state: string;
  children: ReactNode;
}

/**
 * Swaps small in-place content, such as a control's icon, with a quick scale and fade. The parent
 * must be positioned and sized: the leaving content is taken out of the layout.
 */
export function IconSwap({ state, children }: IconSwapProps) {
  return (
    <LazyMotion features={domAnimation}>
      <AnimatePresence mode="popLayout" initial={false}>
        <m.span
          key={state}
          data-state={state}
          className="inline-flex size-full items-center justify-center"
          initial={{ opacity: 0, scale: 0.5 }}
          animate={{ opacity: 1, scale: 1 }}
          exit={{ opacity: 0, scale: 0.5 }}
          transition={SWAP_TRANSITION}
        >
          {children}
        </m.span>
      </AnimatePresence>
    </LazyMotion>
  );
}
