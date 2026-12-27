import { Bot } from "lucide-react";

import { DisabledReason } from "@/components/ui/DisabledReason";
import { useOptionalChatDock, type InvestigationSurface } from "@/contexts/ChatDockContext";
import { useFeatureAvailability } from "@/contexts/RuntimeCapabilitiesContext";
import type { InvestigationTarget } from "@/types/agentChat";

interface InvestigateWithAiButtonProps {
  /** The failure; without an execution there is nothing to investigate and nothing renders. */
  target: InvestigationTarget | null;
  /** The floating window above a modal, or the docked sidebar on a page. */
  surface?: InvestigationSurface;
  size?: "xs" | "sm";
  className?: string;
}

/**
 * One click from a failure's log to an AI investigation of it: the chat opens
 * with the recorded logs, identifiers and the source the assistant can read,
 * and asks for an evidence-backed cause. Clicking again resumes that chat; after
 * New chat in it, a click starts a fresh investigation.
 */
export function InvestigateWithAiButton({
  target,
  surface = "sidebar",
  size = "xs",
  className = "",
}: InvestigateWithAiButtonProps) {
  const dock = useOptionalChatDock();
  const agent = useFeatureAvailability("agent_runtime");
  if (!dock || !target?.executionId) return null;

  return (
    <DisabledReason reason={agent.reason}>
      <button
        type="button"
        className={`btn btn-${size} shrink-0 whitespace-nowrap ${className}`}
        onClick={(event) => {
          // Inside a clickable card, the click must not also select the card.
          event.stopPropagation();
          dock.investigate(target, surface);
        }}
        disabled={!agent.available}
        title={
          agent.available
            ? "Investigate this failure with the logs and the QDash source"
            : undefined
        }
      >
        <Bot data-icon="inline-start" aria-hidden="true" />
        Investigate with AI
      </button>
    </DisabledReason>
  );
}
