import { useId, useState } from "react";

import { Ban, CircleX, Code2, PanelRightOpen } from "lucide-react";

import type { TraceStep } from "@/types/agentChat";
import { FigureStrip } from "@/features/chat/ChatFigures";
import { CODEMODE_STATUS, ChatCodemodeSheet, callCount } from "@/features/chat/ChatCodemodeSheet";
import { useOpenCodemodeSheet } from "@/features/chat/ChatCodemodeSheetHost";
import { codemodeData, codemodeFailure } from "@/features/chat/codemodeData";
import { LiveCode } from "@/features/chat/ToolStepDetails";
import { formatDuration, stepTitle } from "@/features/chat/traceActivity";

type ToolStep = Extract<TraceStep, { kind: "tool" }>;

/**
 * A Code Mode script in the trace: what it is doing, how long it took, how many tool calls it
 * made and how many failed, and why it failed. The script, its calls and its output open in a
 * sheet; while the model writes the script, the code can also be followed in place.
 */
export function ChatCodemodeCard({
  step,
  now,
  showFigures = true,
}: {
  step: ToolStep;
  now: number;
  /** False when a folded group or the message already shows the step's figures. */
  showFigures?: boolean;
}) {
  // Inside a trace the trace holds the sheet, so it outlives this card; alone, the card does.
  const openInHost = useOpenCodemodeSheet();
  const [sheetOpen, setSheetOpen] = useState(false);
  const [codeOpen, setCodeOpen] = useState(false);
  const codeId = useId();
  const data = codemodeData(step);
  const failure = codemodeFailure(step, data);
  const drafting = step.status === "drafting";
  const active = drafting || step.status === "running";
  const failed = step.status === "error";
  const cancelled = step.status === "cancelled";
  const Icon = failed ? CircleX : cancelled ? Ban : Code2;
  const title = stepTitle(step);

  return (
    <div
      className={`min-w-0 rounded-box border px-2.5 py-2 ${
        failed ? "border-error/40 bg-error/5" : "border-base-300 bg-base-100"
      }`}
      data-testid="codemode-card"
      data-status={step.status}
    >
      <div className="flex min-w-0 items-center gap-2 text-sm">
        <Icon
          className={`w-3.5 h-3.5 shrink-0 ${failed ? "text-error" : "text-base-content/45"}`}
          strokeWidth={1.75}
          aria-hidden="true"
        />
        <span
          className={`min-w-0 truncate ${
            active
              ? "loader-text-shimmer"
              : cancelled
                ? "text-base-content/45"
                : "text-base-content/75"
          }`}
        >
          {title}
        </span>
        <span className="sr-only">{CODEMODE_STATUS[step.status].label}</span>
        {!drafting && !cancelled && (
          <span className="shrink-0 text-xs tabular-nums text-base-content/40">
            {formatDuration((step.endedAt ?? now) - step.startedAt)}
          </span>
        )}
        {data.total > 0 && (
          <span className="badge badge-ghost badge-sm shrink-0 tabular-nums">
            {callCount(data.total)}
          </span>
        )}
        {data.failed > 0 && (
          <span className="badge badge-soft badge-error badge-sm shrink-0 tabular-nums">
            {data.failed} failed
          </span>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-1">
          {drafting && data.script !== undefined && (
            <button
              type="button"
              onClick={() => setCodeOpen(!codeOpen)}
              aria-expanded={codeOpen}
              aria-controls={codeId}
              className="btn btn-ghost btn-xs text-base-content/60"
            >
              {codeOpen ? "Hide code" : "Show code"}
            </button>
          )}
          <button
            type="button"
            onClick={() => (openInHost ? openInHost(step) : setSheetOpen(true))}
            className="btn btn-ghost btn-xs text-base-content/70"
            aria-haspopup="dialog"
            aria-label={`Inspect script: ${title}`}
          >
            <PanelRightOpen className="size-3.5" data-icon="inline-start" aria-hidden="true" />
            Inspect
          </button>
        </span>
      </div>
      {failure && (
        <p
          className="mt-1 truncate pl-5.5 font-mono text-xs text-error"
          title={failure}
          data-testid="codemode-failure"
        >
          {failure}
        </p>
      )}
      {drafting && data.script !== undefined && (
        <div id={codeId} hidden={!codeOpen} className="mt-1.5">
          {codeOpen && <LiveCode language="javascript">{data.script}</LiveCode>}
        </div>
      )}
      {showFigures && step.figures && step.figures.length > 0 && (
        <FigureStrip paths={step.figures} compact className="mt-1.5 pl-5.5" />
      )}
      {!openInHost && (
        <ChatCodemodeSheet step={step} now={now} open={sheetOpen} onOpenChange={setSheetOpen} />
      )}
    </div>
  );
}
