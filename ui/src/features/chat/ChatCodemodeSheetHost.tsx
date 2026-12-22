import { createContext, useCallback, useContext, useState, type ReactNode } from "react";

import type { TraceStep } from "@/types/agentChat";
import { ChatCodemodeSheet } from "@/features/chat/ChatCodemodeSheet";

type ToolStep = Extract<TraceStep, { kind: "tool" }>;

const OpenCodemodeSheetContext = createContext<((step: ToolStep) => void) | null>(null);

/** Opens a script's sheet in the enclosing host, or null outside one (a card then keeps its own). */
export function useOpenCodemodeSheet(): ((step: ToolStep) => void) | null {
  return useContext(OpenCodemodeSheetContext);
}

/**
 * Holds the one open Code Mode sheet of a trace, above the cards that open it. A card can
 * unmount while its sheet is open (a folded group shows a running script's card, then drops it
 * once the script succeeds), so the sheet lives here and follows the step by its position in the
 * trace, which, unlike a draft's ID, never changes; it shows the step's latest state.
 */
export function CodemodeSheetHost({
  steps,
  now,
  children,
}: {
  steps: TraceStep[];
  now: number;
  children: ReactNode;
}) {
  const [sheet, setSheet] = useState<{ index: number; open: boolean } | null>(null);
  const open = useCallback(
    (step: ToolStep) => {
      const index = steps.indexOf(step);
      if (index >= 0) setSheet({ index, open: true });
    },
    [steps],
  );
  const shown = sheet ? steps[sheet.index] : undefined;
  return (
    <OpenCodemodeSheetContext.Provider value={open}>
      {children}
      {sheet && shown?.kind === "tool" && (
        <ChatCodemodeSheet
          step={shown}
          now={now}
          open={sheet.open}
          onOpenChange={(next) => setSheet({ index: sheet.index, open: next })}
        />
      )}
    </OpenCodemodeSheetContext.Provider>
  );
}
