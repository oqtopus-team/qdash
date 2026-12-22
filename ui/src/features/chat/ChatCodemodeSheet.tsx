import { useState } from "react";

import { X } from "lucide-react";

import type { TraceStep } from "@/types/agentChat";
import { CodeBlock } from "@/components/ui/CodeBlock";
import { CopyFeedbackIcon } from "@/components/ui/CopyFeedbackIcon";
import { Drawer, DrawerContent, DrawerDescription, DrawerTitle } from "@/components/ui/Drawer";
import { useToast } from "@/components/ui/Toast";
import { ViewSwitch } from "@/components/ui/ViewSwitch";
import { useCopiedFeedback } from "@/hooks/useCopiedFeedback";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { copyText } from "@/lib/utils/clipboard";
import { callLabel, codemodeData, type CodemodeData } from "@/features/chat/codemodeData";
import { LiveCode } from "@/features/chat/ToolStepDetails";
import { formatDuration, stepTitle } from "@/features/chat/traceActivity";

type ToolStep = Extract<TraceStep, { kind: "tool" }>;

type SheetTab = "steps" | "script" | "output";

/** A script's state in words, for the sheet's badge and the card's screen-reader text. */
export const CODEMODE_STATUS: Record<ToolStep["status"], { label: string; badge: string }> = {
  drafting: { label: "Writing", badge: "badge-info" },
  running: { label: "Running", badge: "badge-info" },
  done: { label: "Done", badge: "badge-success" },
  error: { label: "Failed", badge: "badge-error" },
  cancelled: { label: "Not run", badge: "badge-ghost" },
};

/** `4 calls`, `1 call`. */
export const callCount = (n: number) => `${n} call${n === 1 ? "" : "s"}`;

/** The tab the sheet opens on: what is most worth reading for the script's state. */
function defaultTab(step: ToolStep, data: CodemodeData): SheetTab {
  if (step.status === "drafting") return "script";
  if (data.calls.length > 0) return "steps";
  return step.status === "error" ? "output" : "script";
}

function callBadge(status: string): string {
  if (status === "error") return "badge-error";
  if (status === "done" || status === "ok") return "badge-success";
  return "badge-ghost";
}

function StepsPanel({ step, data }: { step: ToolStep; data: CodemodeData }) {
  if (data.calls.length === 0) {
    const active = step.status === "drafting" || step.status === "running";
    return (
      <p className="text-sm text-base-content/60">
        {active ? "The calls appear when the script finishes." : "The script made no tool calls."}
      </p>
    );
  }
  const hidden = data.total - data.calls.length;
  return (
    <>
      {hidden > 0 && (
        <p className="mb-2 text-xs text-base-content/60" data-testid="codemode-calls-capped">
          Showing the first {data.calls.length} of {data.total} calls
          {data.failed > data.calls.filter((call) => call.status === "error").length
            ? "; failed calls past these are counted but not listed."
            : "."}
        </p>
      )}
      <ol className="flex flex-col gap-2" data-testid="codemode-calls">
        {data.calls.map((call, i) => (
          <li
            key={`${call.name}-${i}`}
            className={`rounded-box border px-3 py-2 ${
              call.status === "error" ? "border-error/40 bg-error/10" : "border-base-300"
            }`}
          >
            <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
              <span className="text-xs tabular-nums text-base-content/40">{i + 1}</span>
              <span className="min-w-0 text-sm font-medium text-base-content/85">
                {callLabel(call.name)}
              </span>
              <span className="min-w-0 truncate font-mono text-xs text-base-content/50">
                {call.name}
              </span>
              <span className="ml-auto flex shrink-0 items-center gap-2">
                {call.durationMs !== undefined && (
                  <span className="text-xs tabular-nums text-base-content/50">
                    {Math.round(call.durationMs)} ms
                  </span>
                )}
                <span className={`badge badge-soft badge-sm ${callBadge(call.status)}`}>
                  {call.status}
                </span>
              </span>
            </div>
            {call.error && (
              <p className="mt-1 whitespace-pre-wrap break-words font-mono text-xs text-error">
                {call.error}
              </p>
            )}
          </li>
        ))}
      </ol>
    </>
  );
}

function ScriptPanel({ step, data }: { step: ToolStep; data: CodemodeData }) {
  if (step.status === "drafting") {
    return data.script !== undefined ? (
      <LiveCode language="javascript">{data.script}</LiveCode>
    ) : (
      <p className="text-sm text-base-content/60">Writing the script…</p>
    );
  }
  if (!data.script) return <p className="text-sm text-base-content/60">No script was kept.</p>;
  return <CodeBlock language="javascript">{data.script}</CodeBlock>;
}

function OutputPanel({ step, data }: { step: ToolStep; data: CodemodeData }) {
  const { copied, markCopied, resetCopied } = useCopiedFeedback();
  const toast = useToast();
  const failed = step.status === "error";
  if (!data.output) {
    const active = step.status === "drafting" || step.status === "running";
    return (
      <p className="text-sm text-base-content/60">
        {active ? "The script has not finished yet." : "The script printed nothing."}
      </p>
    );
  }
  const copy = () =>
    copyText(data.output).then(markCopied, () => {
      resetCopied();
      toast.error("Failed to copy output");
    });
  return (
    <div
      className={`overflow-hidden rounded-box border ${
        failed ? "border-error/40" : "border-base-300"
      }`}
    >
      <div className="flex items-center justify-between border-b border-base-300/50 bg-base-200/60 px-3 py-1.5 text-xs">
        <span className={failed ? "text-error" : "text-base-content/60"}>
          {failed ? "Output · failed" : "Output"}
        </span>
        <button
          type="button"
          onClick={copy}
          className={`btn btn-ghost btn-xs gap-1 ${
            copied ? "text-success" : "text-base-content/60 hover:text-base-content"
          }`}
          aria-label={copied ? "Output copied" : "Copy output"}
        >
          <CopyFeedbackIcon copied={copied} data-icon="inline-start" />
          {copied ? <span aria-live="polite">Copied</span> : "Copy"}
        </button>
      </div>
      <pre
        className={`m-0 max-h-[60dvh] overflow-auto whitespace-pre-wrap break-words p-3 font-mono text-xs leading-relaxed ${
          failed ? "bg-error/10 text-base-content/85" : "text-base-content/80"
        }`}
        data-testid="codemode-output"
      >
        {data.output}
      </pre>
    </div>
  );
}

/** The sheet's body; mounted per opening, so each opening starts on the default tab. */
function SheetBody({ step, now, onClose }: { step: ToolStep; now: number; onClose: () => void }) {
  const data = codemodeData(step);
  // Until the user picks a tab, the sheet follows the script: Script while it is written,
  // Steps once its calls are known.
  const [picked, setPicked] = useState<SheetTab | null>(null);
  const tab = picked ?? defaultTab(step, data);
  const status = CODEMODE_STATUS[step.status];
  const ran = step.status !== "drafting" && step.status !== "cancelled";
  const summary = [
    "Code Mode script",
    ...(ran ? [formatDuration((step.endedAt ?? now) - step.startedAt)] : []),
    ...(data.total ? [callCount(data.total)] : []),
    ...(data.failed ? [`${data.failed} failed`] : []),
  ].join(" · ");
  const tabs = [
    {
      value: "steps" as const,
      label: `Steps${data.total ? ` (${data.total})` : ""}`,
    },
    { value: "script" as const, label: "Script" },
    { value: "output" as const, label: "Output" },
  ];
  return (
    <>
      <header className="flex shrink-0 items-start gap-3 border-b border-base-300 px-4 py-3">
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-2">
            <span className={`badge badge-soft badge-sm ${status.badge}`}>{status.label}</span>
            <DrawerTitle className="truncate text-base font-semibold">
              {stepTitle(step)}
            </DrawerTitle>
          </div>
          <DrawerDescription className="mt-1 tabular-nums">{summary}</DrawerDescription>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="btn btn-ghost btn-sm btn-square"
          aria-label="Close"
        >
          <X className="size-4" aria-hidden="true" />
        </button>
      </header>
      <div className="shrink-0 px-4 pt-3">
        <ViewSwitch
          items={tabs}
          value={tab}
          onValueChange={setPicked}
          ariaLabel="Script details"
          size="sm"
        />
      </div>
      <div
        role="tabpanel"
        aria-label={tabs.find((t) => t.value === tab)?.label}
        className="min-h-0 flex-1 overflow-y-auto px-4 pt-3 pb-4"
        data-testid="codemode-panel"
        data-tab={tab}
      >
        {tab === "steps" && <StepsPanel step={step} data={data} />}
        {tab === "script" && <ScriptPanel step={step} data={data} />}
        {tab === "output" && <OutputPanel step={step} data={data} />}
      </div>
    </>
  );
}

/**
 * A Code Mode script in full: the tool calls it made, the script, and what it printed. A sheet
 * on the right edge, or the bottom edge on a narrow screen, over whichever chat surface opened it.
 */
export function ChatCodemodeSheet({
  step,
  now,
  open,
  onOpenChange,
}: {
  step: ToolStep;
  now: number;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const wide = useMediaQuery("(min-width: 768px)");
  const side = wide ? "right" : "bottom";
  return (
    <Drawer open={open} onOpenChange={onOpenChange} direction={side}>
      <DrawerContent side={side} className={wide ? "" : "h-[85dvh]"}>
        {open && <SheetBody step={step} now={now} onClose={() => onOpenChange(false)} />}
      </DrawerContent>
    </Drawer>
  );
}
