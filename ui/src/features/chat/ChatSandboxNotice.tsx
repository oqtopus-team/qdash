import { ChevronRight, Info } from "lucide-react";

/**
 * Says that the Agent has no shell or file tools here. Chat still works, so unlike
 * `FeatureUnavailableNotice` it takes one line above the composer and opens to the reason.
 */
export function ChatSandboxNotice({ reason }: { reason: string }) {
  return (
    <div role="note" className="mb-2 text-left text-xs text-base-content/70">
      <details className="group">
        <summary className="flex w-fit cursor-pointer list-none items-start gap-1.5 rounded-field px-1 focus-visible:outline-2 focus-visible:outline-primary [&::-webkit-details-marker]:hidden">
          <Info className="mt-px h-3.5 w-3.5 shrink-0 text-info" aria-hidden="true" />
          <span>Shell and file tools are not available on this server</span>
          <ChevronRight
            className="mt-px h-3.5 w-3.5 shrink-0 transition-transform group-open:rotate-90"
            aria-hidden="true"
          />
        </summary>
        <p className="mt-1 pl-6">{reason}</p>
      </details>
    </div>
  );
}
