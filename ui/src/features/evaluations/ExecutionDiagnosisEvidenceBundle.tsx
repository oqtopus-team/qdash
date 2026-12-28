import { Download } from "lucide-react";
import { AppLink } from "@/components/ui/AppLink";
import { CopyFeedbackIcon } from "@/components/ui/CopyFeedbackIcon";
import { useState } from "react";

import {
  getExecutionDiagnosisBundle,
  getGetExecutionDiagnosisBundleQueryKey,
  useGetExecutionDiagnosisBundle,
} from "@/client/evaluation/evaluation";
import { formatDiagnosisDuration } from "@/features/execution/executionTriageDisplay";
import { useToast } from "@/components/ui/Toast";
import { useCopiedFeedback } from "@/hooks/useCopiedFeedback";
import type { ExecutionDiagnosisBundleResponse, ExecutionTriageToolStep } from "@/schemas";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import { copyText } from "@/lib/utils/clipboard";
import { saveBlob } from "@/lib/utils/download";

import { executionDetailHref } from "@/lib/executionArea";

import {
  type InputLineageInput,
  type InputLineageTaskSummary,
  type QubitContextSummary,
  diagnosisBundleFilename,
  evaluationVerdictLabel,
  formatDelta,
  formatEvidenceValue,
  summarizeTriageContext,
} from "./executionDiagnosisBundle";

function bundleJson(bundle: ExecutionDiagnosisBundleResponse): string {
  return JSON.stringify(bundle, null, 2);
}

/** Save the diagnosis with its triage context and tool trace as one JSON file. */
export function DiagnosisBundleDownloadButton({
  evaluationId,
  executionId,
}: {
  evaluationId: string;
  executionId: string;
}) {
  const toast = useToast();
  const [downloading, setDownloading] = useState(false);

  const download = async () => {
    setDownloading(true);
    try {
      const response = await getExecutionDiagnosisBundle(evaluationId);
      saveBlob(
        new Blob([bundleJson(response.data)], { type: "application/json" }),
        diagnosisBundleFilename(executionId, evaluationId),
      );
    } catch (error) {
      toast.error(getApiErrorMessage(error, "Could not download the diagnosis"));
    } finally {
      setDownloading(false);
    }
  };

  return (
    <button
      type="button"
      className="btn btn-ghost btn-sm"
      onClick={download}
      disabled={downloading}
      title="The diagnosis, its triage context, and its tool trace, for post-analysis"
    >
      {downloading ? (
        <span data-icon="inline-start" className="loading loading-spinner loading-xs" />
      ) : (
        <Download data-icon="inline-start" aria-hidden="true" />
      )}
      Download JSON
    </button>
  );
}

function ToolTrace({ steps }: { steps: ExecutionTriageToolStep[] }) {
  if (steps.length === 0) {
    return <p className="text-xs text-base-content/60">No tool calls were recorded.</p>;
  }
  return (
    <ol aria-label="Tool trace" className="space-y-1 text-xs">
      {steps.map((step, index) => {
        const evaluation = step.evaluation;
        const verdict = evaluation ? evaluationVerdictLabel(evaluation) : null;
        return (
          // The trace never reorders, so its position names the call.
          <li key={index} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span className="w-6 shrink-0 text-right font-mono text-base-content/50">
              {index + 1}.
            </span>
            <span className="font-mono">{step.tool}</span>
            <span className="text-base-content/60">
              {formatDiagnosisDuration(step.duration_ms) ?? "not ended"}
            </span>
            {step.is_error ? <span className="badge badge-error badge-xs">Error</span> : null}
            {evaluation ? (
              <span className="text-base-content/70">
                {[verdict, evaluation.model, evaluation.task_id].filter(Boolean).join(" · ")}
              </span>
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}

const taskResultHref = (taskId: string) => `/task-results/${encodeURIComponent(taskId)}`;
const linkClass = "link link-hover link-primary";

function LineageInputRow({ input, chipId }: { input: InputLineageInput; chipId?: string }) {
  const unit = input.unit ? ` ${input.unit}` : "";
  const producer = input.taskName ?? input.taskId ?? "unknown task";
  return (
    <li className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
      <span className="font-mono text-base-content/50">d{input.depth}</span>
      <span className="font-mono">
        {input.parameterName}
        {input.qid ? ` (${input.qid})` : ""}: {formatEvidenceValue(input.value)}
        {unit}
        {input.version !== undefined ? ` v${input.version}` : ""}
      </span>
      <span className="text-base-content/60">from</span>
      {input.taskId ? (
        <AppLink href={taskResultHref(input.taskId)} className={linkClass}>
          {producer} ({input.taskId})
        </AppLink>
      ) : (
        <span>{producer}</span>
      )}
      {input.producerStatus ? (
        <span className="text-base-content/70">{input.producerStatus}</span>
      ) : null}
      {input.sameExecution ? (
        <span className="text-base-content/60">this execution</span>
      ) : input.executionId ? (
        <span className="text-base-content/60">
          earlier execution{" "}
          {chipId ? (
            <AppLink href={executionDetailHref(chipId, input.executionId)} className={linkClass}>
              {input.executionId}
            </AppLink>
          ) : (
            <span className="font-mono">{input.executionId}</span>
          )}
        </span>
      ) : null}
    </li>
  );
}

function InputLineage({
  entries,
  chipId,
}: {
  entries: InputLineageTaskSummary[];
  chipId?: string;
}) {
  return (
    <ul aria-label="Input lineage" className="mt-1 space-y-1">
      {entries.map((entry, index) => (
        // A flagged task without an id is still listed, so its position keys it.
        <li key={entry.taskId ?? index}>
          <p className="text-base-content/70">
            Inputs of{" "}
            {entry.taskId ? (
              <AppLink href={taskResultHref(entry.taskId)} className={linkClass}>
                {entry.taskName} ({entry.taskId})
              </AppLink>
            ) : (
              entry.taskName
            )}
            {entry.taskStatus ? ` · ${entry.taskStatus}` : ""}
            {entry.status !== "ok" ? ` · ${entry.status.replace("_", " ")}` : ""}
            {entry.note ? ` (${entry.note})` : ""}
            {entry.status === "ok" && entry.inputs.length === 0 ? " · no recorded inputs" : ""}
          </p>
          {entry.inputs.length > 0 ? (
            <ul className="ml-3 space-y-0.5">
              {entry.inputs.map((input, inputIndex) => (
                <LineageInputRow
                  key={`${input.parameterName}:${input.taskId ?? ""}:${inputIndex}`}
                  input={input}
                  chipId={chipId}
                />
              ))}
            </ul>
          ) : null}
          {entry.omitted || entry.droppedOtherChip ? (
            <p className="ml-3 text-base-content/60">
              {[
                entry.omitted ? `${entry.omitted} more input(s) omitted` : null,
                entry.droppedOtherChip
                  ? `${entry.droppedOtherChip} node(s) from another chip dropped`
                  : null,
              ]
                .filter(Boolean)
                .join(" · ")}
            </p>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

function QubitContext({ qubit, chipId }: { qubit: QubitContextSummary; chipId?: string }) {
  return (
    <li className="rounded border border-base-300 p-2">
      <div className="flex flex-wrap items-baseline gap-2">
        <span className="font-medium">Qubit {qubit.qid}</span>
        <span className="text-base-content/60">{qubit.flagged.join(", ")}</span>
      </div>
      <p className="mt-1 text-base-content/70">
        Provenance: {qubit.provenanceStatus.replace("_", " ")}
        {qubit.provenanceNote ? ` (${qubit.provenanceNote})` : ""}
        {qubit.provenanceStatus === "ok" ? ` · ${qubit.lineageCount} lineage trace(s)` : ""}
        {` · ${qubit.figureCount} figure handle(s)`}
      </p>
      {qubit.parameters.length > 0 ? (
        <ul className="mt-1 space-y-0.5 font-mono">
          {qubit.parameters.map((parameter) => {
            const unit = parameter.unit ? ` ${parameter.unit}` : "";
            // The previous value keeps its own unit; the delta is in the newest's.
            const previousUnit =
              parameter.previousUnit === undefined
                ? unit
                : parameter.previousUnit
                  ? ` ${parameter.previousUnit}`
                  : "";
            if (parameter.status !== "ok") {
              return (
                <li key={parameter.name}>
                  {parameter.name}: read {parameter.status} {parameter.error ?? ""}
                </li>
              );
            }
            return (
              <li key={parameter.name}>
                {parameter.name}: {formatEvidenceValue(parameter.latest)}
                {unit}
                {parameter.previous !== undefined
                  ? ` (previous ${formatEvidenceValue(parameter.previous)}${previousUnit}${
                      parameter.delta !== undefined
                        ? `, ${formatDelta(parameter.delta)}${unit}`
                        : ""
                    })`
                  : ""}
                {` · ${parameter.versions ?? 0} version(s)`}
              </li>
            );
          })}
        </ul>
      ) : null}
      {qubit.missingParameters.length > 0 ? (
        <p className="mt-1 text-base-content/60">
          No history on this chip: {qubit.missingParameters.join(", ")}
        </p>
      ) : null}
      {qubit.inputLineage.length > 0 ? (
        <InputLineage entries={qubit.inputLineage} chipId={chipId} />
      ) : null}
    </li>
  );
}

function TriageContext({
  context,
}: {
  context: ExecutionDiagnosisBundleResponse["triage_context"];
}) {
  const toast = useToast();
  const { copied, markCopied, resetCopied } = useCopiedFeedback();
  const summary = summarizeTriageContext(context);
  if (!summary) {
    return (
      <p className="text-xs text-base-content/60">
        No triage context was recorded: the Agent did not build one, or it exceeded the stored size.
      </p>
    );
  }
  const raw = JSON.stringify(context, null, 2);
  const copy = async () => {
    try {
      await copyText(raw);
      markCopied();
      toast.success("Triage context copied");
    } catch {
      resetCopied();
      toast.error("Failed to copy the triage context");
    }
  };
  return (
    <div className="space-y-2 text-xs">
      <p>
        Flagged: {summary.flaggedQids.join(", ") || "none"}
        {summary.omittedQids.length > 0 ? ` (omitted: ${summary.omittedQids.join(", ")})` : ""}
      </p>
      <p>
        Cooldown: {summary.cooldown.status.replace("_", " ")} · {summary.cooldown.label}
      </p>
      {summary.qubits.length > 0 ? (
        <ul aria-label="Triage context by qubit" className="space-y-2">
          {summary.qubits.map((qubit) => (
            <QubitContext key={qubit.qid} qubit={qubit} chipId={summary.chipId} />
          ))}
        </ul>
      ) : null}
      <details>
        <summary className="cursor-pointer text-base-content/70">Raw triage context</summary>
        <div className="mt-2 space-y-2">
          <button type="button" className="btn btn-ghost btn-xs" onClick={copy}>
            <CopyFeedbackIcon copied={copied} data-icon="inline-start" />
            Copy JSON
          </button>
          <pre className="max-h-96 overflow-auto rounded bg-base-200 p-2 font-mono text-[11px]">
            {raw}
          </pre>
        </div>
      </details>
    </div>
  );
}

function BundleBody({ evaluationId, version }: { evaluationId: string; version: string }) {
  // The diagnosis's state is part of the key, so a section opened while the Agent still ran
  // reads the bundle again once it settles.
  const { data, isLoading, isError } = useGetExecutionDiagnosisBundle(evaluationId, {
    query: { queryKey: [...getGetExecutionDiagnosisBundleQueryKey(evaluationId), version] },
  });
  if (isLoading) return <span className="loading loading-spinner loading-sm" />;
  if (isError || !data) {
    return (
      <p role="alert" className="text-xs text-error">
        Failed to load the triage context and tool trace.
      </p>
    );
  }
  const bundle = data.data;
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <section aria-labelledby="diagnosis-trace-heading">
        <h3 id="diagnosis-trace-heading" className="mb-2 text-xs font-medium">
          Tool trace
        </h3>
        <ToolTrace steps={bundle.tool_trace ?? []} />
      </section>
      <section aria-labelledby="diagnosis-context-heading">
        <h3 id="diagnosis-context-heading" className="mb-2 text-xs font-medium">
          Triage context &amp; provenance
        </h3>
        <TriageContext context={bundle.triage_context ?? null} />
      </section>
    </div>
  );
}

/**
 * What the diagnosis's Agent turn worked from: its tool calls in order and the triage context
 * it was given. The bundle is read only once the section is opened, and again when `version`
 * changes while it is open.
 */
export function DiagnosisEvidenceBundle({
  evaluationId,
  toolCallCount,
  version,
}: {
  evaluationId: string;
  toolCallCount: number | null;
  /** Changes whenever the diagnosis does (its status and completion), to read the bundle again. */
  version: string;
}) {
  const [open, setOpen] = useState(false);
  return (
    <details
      className="mt-6 rounded-lg border border-base-300 bg-base-100 p-4"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="cursor-pointer text-sm font-medium">
        Provenance &amp; tool trace
        {toolCallCount != null ? (
          <span className="ml-2 text-xs font-normal text-base-content/60">
            {toolCallCount} tool call{toolCallCount === 1 ? "" : "s"}
          </span>
        ) : null}
      </summary>
      {open ? (
        <div className="mt-3">
          <BundleBody evaluationId={evaluationId} version={version} />
        </div>
      ) : null}
    </details>
  );
}
