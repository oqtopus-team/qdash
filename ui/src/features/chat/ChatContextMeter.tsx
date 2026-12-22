import { useState } from "react";
import { ArrowRightLeft, Gauge, Layers } from "lucide-react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/Popover";
import type { AgentChatContextResponse } from "@/schemas";
import {
  contextLevel,
  formatShare,
  formatTokens,
  type ContextLevel,
} from "@/features/chat/useChatContext";

const LEVEL_TEXT: Record<ContextLevel, string> = {
  normal: "text-base-content/55",
  warning: "text-warning",
  error: "text-error",
};

const LEVEL_PROGRESS: Record<ContextLevel, string> = {
  normal: "progress-primary",
  warning: "progress-warning",
  error: "progress-error",
};

/** The meter's short text: the share of the window, or the tokens when the window is unknown. */
function meterLabel(usage: AgentChatContextResponse): string {
  const { estimated_tokens: tokens, utilization, context_window: window } = usage;
  if (utilization != null && window != null) return formatShare(utilization, tokens);
  return `${formatTokens(tokens)} tokens`;
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-3">
      <dt className="text-base-content/60">{label}</dt>
      <dd className="tabular-nums">{value}</dd>
    </div>
  );
}

/**
 * How full the chat's model context is, as a small pill; opening it shows the details and
 * offers to compact the context or continue in a new chat.
 */
export function ChatContextMeter({
  usage,
  isStreaming,
  isCompacting,
  onCompact,
  onHandoff,
}: {
  usage: AgentChatContextResponse;
  isStreaming: boolean;
  isCompacting: boolean;
  onCompact: () => void;
  onHandoff: () => void;
}) {
  const [open, setOpen] = useState(false);
  const level = contextLevel(usage.utilization);
  const window = usage.context_window ?? null;
  const percent = usage.utilization != null ? Math.min(usage.utilization * 100, 100) : null;
  const latest = usage.latest_compaction ?? null;
  const busy = isStreaming || isCompacting;

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          className={`btn btn-ghost btn-xs shrink-0 gap-1 font-normal tabular-nums ${LEVEL_TEXT[level]}`}
          aria-label={`Context: ${meterLabel(usage)} used. Show details`}
        >
          <Gauge data-icon="inline-start" aria-hidden="true" />
          {meterLabel(usage)}
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" side="top" className="w-72 p-3 text-xs" aria-label="Context">
        <p className="text-sm font-medium">Context</p>
        <p className="mt-1 text-base-content/60">
          {window != null
            ? `${formatTokens(usage.estimated_tokens)} of ${formatTokens(window)} tokens`
            : `${formatTokens(usage.estimated_tokens)} tokens; the model's window is unknown`}
          {usage.model ? ` · ${usage.model.name}` : ""}
        </p>
        {percent != null && (
          <progress
            className={`progress mt-2 h-1.5 w-full ${LEVEL_PROGRESS[level]}`}
            value={percent}
            max={100}
            aria-label="Context used"
          />
        )}
        {level !== "normal" && (
          <p className={`mt-2 ${LEVEL_TEXT[level]}`}>
            {level === "error"
              ? "The context is nearly full. Compact it or continue in a new chat."
              : "The context is filling up. Earlier messages will be summarized soon."}
          </p>
        )}
        <dl className="mt-3 space-y-1">
          <Stat label="Messages in context" value={String(usage.active_message_count)} />
          <Stat label="Compactions" value={String(usage.compaction_count)} />
        </dl>
        {latest && (
          <details className="mt-3 rounded-box border border-base-content/10">
            <summary className="flex cursor-pointer items-center gap-1.5 px-2 py-1.5 text-base-content/70">
              <Layers className="w-3 h-3" aria-hidden="true" />
              Latest summary
            </summary>
            <div className="max-h-48 overflow-y-auto border-t border-base-content/10 px-2 py-1.5 whitespace-pre-wrap break-words text-base-content/80">
              {latest.summary}
            </div>
          </details>
        )}
        <div className="mt-3 flex flex-col gap-1.5">
          <button
            type="button"
            className="btn btn-sm justify-start"
            disabled={busy}
            onClick={() => {
              setOpen(false);
              onCompact();
            }}
          >
            {isCompacting ? (
              <span className="loading loading-spinner loading-xs" data-icon="inline-start" />
            ) : (
              <Layers data-icon="inline-start" aria-hidden="true" />
            )}
            {isCompacting ? "Compacting…" : "Compact context"}
          </button>
          <button
            type="button"
            className="btn btn-sm justify-start"
            disabled={isCompacting}
            onClick={() => {
              setOpen(false);
              onHandoff();
            }}
          >
            <ArrowRightLeft data-icon="inline-start" aria-hidden="true" />
            Handoff to new chat
          </button>
          {isStreaming && (
            <p className="text-base-content/50">Compacting waits until the answer finishes.</p>
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}
