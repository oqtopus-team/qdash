import { ChevronDown, Layers } from "lucide-react";
import type { AgentChatCompactionSchema } from "@/schemas";
import type { ChatMessage } from "@/types/agentChat";

/**
 * Where a compaction falls in the thread, as the index of the message the boundary follows
 * (-1 puts it above every message), by durable entry ID.
 *
 * Only saved answers carry an entry ID. When the first kept entry is one of them, the cut
 * fell inside that turn: its question was summarized, so the boundary goes right before the
 * answer. Otherwise it goes after the last answer older than the first kept entry, which
 * keeps the next question below. The summary is written after the entries it keeps, so its
 * own ID is only the fallback when the first kept entry is unknown.
 */
export function compactionIndex(
  messages: readonly ChatMessage[],
  compaction: Pick<AgentChatCompactionSchema, "entry_id" | "first_kept_entry_id">,
): number {
  const firstKept = compaction.first_kept_entry_id;
  const at = Number(firstKept ?? compaction.entry_id);
  if (firstKept != null) {
    const kept = messages.findIndex(
      (message) => message.entryId !== undefined && Number(message.entryId) === at,
    );
    if (kept !== -1) return kept - 1;
  }
  let index = -1;
  messages.forEach((message, i) => {
    if (message.entryId !== undefined && Number(message.entryId) < at) index = i;
  });
  return index;
}

/**
 * Marks where earlier history was summarized: from here on the model sees the messages
 * above only through the summary, which the user can expand.
 */
export function ChatCompactionBoundary({
  compaction,
  count,
}: {
  compaction: AgentChatCompactionSchema;
  count: number;
}) {
  return (
    <details className="group rounded-box border border-dashed border-base-content/15 text-xs">
      <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2 text-base-content/60 hover:text-base-content [&::-webkit-details-marker]:hidden">
        <Layers className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
        <span className="min-w-0 flex-1">
          Earlier messages were summarized
          {count > 1 ? ` (${count} times)` : ""}. The model sees them only as this summary.
        </span>
        <ChevronDown
          className="w-3.5 h-3.5 shrink-0 transition-transform group-open:rotate-180"
          aria-hidden="true"
        />
      </summary>
      <div className="max-h-72 overflow-y-auto border-t border-base-content/10 px-3 py-2 whitespace-pre-wrap break-words text-base-content/80">
        {compaction.summary || "The summary is empty."}
      </div>
    </details>
  );
}
