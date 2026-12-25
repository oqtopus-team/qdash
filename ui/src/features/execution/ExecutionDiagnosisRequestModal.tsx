import { useQueryClient } from "@tanstack/react-query";
import { Bot, X } from "lucide-react";
import { useState } from "react";

import { getGetExecutionTriageQueryKey, useTriageExecution } from "@/client/execution/execution";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { FeatureUnavailableNotice } from "@/components/ui/FeatureUnavailableNotice";
import { useToast } from "@/components/ui/Toast";
import { useFeatureAvailability } from "@/contexts/RuntimeCapabilitiesContext";
import { useChatModelSelection } from "@/hooks/useChatModelSelection";
import { useEvaluationModelSelection } from "@/hooks/useEvaluationModelSelection";
import {
  resolveChatModelOption,
  resolveEvaluationModelOption,
  type ModelOverride,
} from "@/lib/agentChat/agentModels";
import {
  levelOfEffort,
  THINKING_CHOICES,
  isAlwaysThinkingModel,
  supportedThinkingChoice,
  thinkingChoiceDescription,
  thinkingChoicesFor,
  thinkingLevelForRequest,
  type ChatThinkingChoice,
  type ChatThinkingLevel,
} from "@/lib/agentChat/chatThinking";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import type {
  ExecutionTriageResponse,
  TriageExecutionBody,
  TriageExecutionRequest,
} from "@/schemas";

/** Starts a read-only diagnosis of the execution, or of one qubit or task result of it. */
function useStartExecutionTriage(executionId: string) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const mutation = useTriageExecution();
  const start = (
    scope?: TriageExecutionBody,
    options?: { onSuccess?: (created: ExecutionTriageResponse) => void },
  ) =>
    mutation.mutate(
      { executionId, data: scope },
      {
        onSuccess: (response) => {
          options?.onSuccess?.(response.data);
          toast.success(
            response.data.status === "skipped_clean"
              ? "Nothing to diagnose: no failed or warned task results"
              : "AI diagnosis started",
          );
        },
        onError: (error) => {
          toast.error(getApiErrorMessage(error, "The AI diagnosis could not be started"));
        },
        onSettled: () => {
          void queryClient.invalidateQueries({
            queryKey: getGetExecutionTriageQueryKey(executionId),
          });
        },
      },
    );
  return { start, isPending: mutation.isPending };
}

/**
 * The request body of one diagnosis. The Agent and evaluation models are sent explicitly so
 * the user's Settings defaults are what run, not the server's own; "auto" thinking sends
 * nothing. Provenance is always sent, so the recorded choice is the one the user saw.
 */
export function buildExecutionTriageRequest({
  qid,
  taskId,
  model,
  thinking,
  evaluationModel,
  includeProvenance = true,
}: {
  qid?: string;
  taskId?: string;
  model?: Pick<ModelOverride, "provider" | "name"> | null;
  thinking: ChatThinkingChoice;
  evaluationModel?: Pick<ModelOverride, "provider" | "name"> | null;
  includeProvenance?: boolean;
}): TriageExecutionRequest {
  const level = thinkingLevelForRequest(thinking);
  return {
    include_provenance: includeProvenance,
    ...(qid ? { qid } : {}),
    ...(taskId ? { task_id: taskId } : {}),
    ...(model ? { chat_model: { provider: model.provider, name: model.name } } : {}),
    ...(level ? { thinking: level } : {}),
    ...(evaluationModel
      ? { evaluation_model: { provider: evaluationModel.provider, name: evaluationModel.name } }
      : {}),
  };
}

/** "Auto (medium)" when the model's configured effort is known, else "Auto". */
function autoLabel(modelDefault: ChatThinkingLevel | null): string {
  return modelDefault ? `Auto (${modelDefault})` : "Auto";
}

function thinkingLabel(choice: ChatThinkingChoice, modelDefault: ChatThinkingLevel | null) {
  if (choice === "auto") return autoLabel(modelDefault);
  return THINKING_CHOICES.find((option) => option.value === choice)?.label ?? choice;
}

function evaluationSummary(
  model: Pick<ModelOverride, "name"> | null,
  noEvaluationModel: boolean,
): string {
  if (model) return model.name;
  return noEvaluationModel
    ? "qcal_evaluate's default fallback"
    : "the server's default evaluation model";
}

interface ExecutionDiagnosisRequestModalProps {
  isOpen: boolean;
  onClose: () => void;
  executionId: string;
  /** What is diagnosed, e.g. "Whole execution" or "CheckRabi · Q46". */
  scopeLabel: string;
  qid?: string;
  taskId?: string;
  /** Called with the diagnosis the request created, before the modal closes. */
  onStarted?: (created: ExecutionTriageResponse) => void;
}

/**
 * Starts a read-only AI diagnosis of an execution, or of one of its qubits or task results,
 * with an Agent model, thinking level, and evaluation model chosen for this request only. The
 * models default to the Settings default chat and evaluation models; picking others here
 * leaves Settings unchanged.
 */
export function ExecutionDiagnosisRequestModal({
  isOpen,
  onClose,
  executionId,
  scopeLabel,
  qid,
  taskId,
  onStarted,
}: ExecutionDiagnosisRequestModalProps) {
  const { start, isPending } = useStartExecutionTriage(executionId);
  const agent = useFeatureAvailability("agent_runtime");
  const chatModels = useChatModelSelection();
  // A model picked for this request only; null keeps the Settings default.
  const [modelKey, setModelKey] = useState<string | null>(null);
  const [thinking, setThinking] = useState<ChatThinkingChoice>("auto");
  // Off diagnoses from the execution alone, to compare with a diagnosis that reads history.
  const [includeProvenance, setIncludeProvenance] = useState(true);
  const option =
    modelKey === null ? chatModels.selected : resolveChatModelOption(chatModels.options, modelKey);
  const resolvedModel = option.resolvedModel ?? null;
  const modelDefault = levelOfEffort(option.reasoningEffort);
  const alwaysThinking = isAlwaysThinkingModel(resolvedModel?.name);
  // Off runs at Low on a model that always thinks, so it is shown and sent as Low.
  const effectiveThinking = supportedThinkingChoice(thinking, alwaysThinking);
  const noModel = chatModels.status === "none";
  // Wait for the list so the Settings default is what gets sent; a failed load leaves the
  // server's default in force.
  const evaluationModels = useEvaluationModelSelection();
  // The evaluation model picked for this request only; null keeps the Settings default.
  const [evaluationModelKey, setEvaluationModelKey] = useState<string | null>(null);
  const evaluationOption =
    evaluationModelKey === null
      ? evaluationModels.selected
      : resolveEvaluationModelOption(evaluationModels.options, evaluationModelKey);
  const resolvedEvaluationModel = evaluationOption.resolvedModel ?? null;
  // Without an evaluation model none is requested and qcal_evaluate resolves its own fallback,
  // so it never blocks a diagnosis; only its list loading does, so the Settings default is
  // what is sent.
  const noEvaluationModel = evaluationModels.status === "none";
  const blocked =
    !agent.available ||
    noModel ||
    chatModels.status === "loading" ||
    evaluationModels.status === "loading";

  // The modal stays mounted between requests, so every way out clears the per-request
  // choices: a reopened request starts from the Settings default.
  const reset = () => {
    setModelKey(null);
    setThinking("auto");
    setEvaluationModelKey(null);
    setIncludeProvenance(true);
  };
  const close = () => {
    if (isPending) return;
    reset();
    onClose();
  };

  const submit = () => {
    const request = buildExecutionTriageRequest({
      qid,
      taskId,
      model: resolvedModel,
      thinking: effectiveThinking,
      evaluationModel: resolvedEvaluationModel,
      includeProvenance,
    });
    start(request, {
      onSuccess: (created) => {
        reset();
        onStarted?.(created);
        onClose();
      },
    });
  };

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && close()}>
      <DialogContent className="max-w-lg">
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2">
            <Bot className="h-5 w-5 text-primary" aria-hidden="true" />
            <DialogTitle className="font-medium">Request AI diagnosis</DialogTitle>
          </div>
          <button
            type="button"
            className="btn btn-sm btn-ghost btn-circle"
            onClick={close}
            disabled={isPending}
            aria-label="Close"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>
        <DialogDescription className="mt-1 text-sm text-base-content/70">
          The Agent reviews the failed and warned task results of {scopeLabel}, reading results and
          figures without running any task. The diagnosis is recorded with the model it ran.
        </DialogDescription>

        <div className="mt-4 space-y-4 text-sm">
          {!agent.available && (
            <FeatureUnavailableNotice title="Agent is not available" reason={agent.reason} />
          )}
          <div className="rounded-md bg-base-200 px-3 py-2">
            <div className="flex justify-between gap-3">
              <span className="text-base-content/60">Execution</span>
              <span className="truncate text-right font-mono">{executionId}</span>
            </div>
            <div className="mt-1 flex justify-between gap-3">
              <span className="text-base-content/60">Scope</span>
              <span className="text-right">{scopeLabel}</span>
            </div>
          </div>

          {chatModels.status === "ready" && (
            <fieldset className="fieldset min-w-0">
              <legend className="fieldset-legend">Agent model</legend>
              <select
                className="select w-full min-w-0 max-w-full"
                value={option.key}
                onChange={(event) => {
                  const key = event.target.value;
                  const next = resolveChatModelOption(chatModels.options, key).resolvedModel;
                  setModelKey(key);
                  // Keep Low after switching away from a model that always thinks.
                  setThinking((current) =>
                    supportedThinkingChoice(current, isAlwaysThinkingModel(next?.name)),
                  );
                }}
                disabled={isPending}
                aria-label="Agent model"
              >
                {chatModels.options.map((choice) => (
                  <option key={choice.key} value={choice.key}>
                    {choice.isConfiguredDefault ? `${choice.label} (default)` : choice.label}
                  </option>
                ))}
              </select>
              <p className="label">
                Used for this diagnosis only. Your default is set in Settings.
              </p>
            </fieldset>
          )}
          {noModel && agent.available && (
            <div role="status" className="alert alert-warning alert-soft text-sm">
              <span>
                No chat model is available: none of the models in chat_models has its API key set.
                An operator sets one in .env and recreates the agent-runtime container.
              </span>
            </div>
          )}

          <fieldset className="fieldset min-w-0">
            <legend className="fieldset-legend">Thinking</legend>
            <select
              className="select w-full min-w-0 max-w-full"
              value={effectiveThinking}
              onChange={(event) => setThinking(event.target.value as ChatThinkingChoice)}
              disabled={isPending || noModel}
              aria-label="Thinking"
            >
              {thinkingChoicesFor(alwaysThinking).map((choice) => (
                <option key={choice.value} value={choice.value}>
                  {choice.value === "auto" ? autoLabel(modelDefault) : choice.label} —{" "}
                  {thinkingChoiceDescription(choice, alwaysThinking)}
                </option>
              ))}
            </select>
          </fieldset>

          {evaluationModels.status === "ready" && (
            <fieldset className="fieldset min-w-0">
              <legend className="fieldset-legend">Evaluation model (qcal_evaluate)</legend>
              <select
                className="select w-full min-w-0 max-w-full"
                value={evaluationOption.key}
                onChange={(event) => setEvaluationModelKey(event.target.value)}
                disabled={isPending || noModel}
                aria-label="Evaluation model"
              >
                {evaluationModels.options.map((choice) => (
                  <option key={choice.key} value={choice.key}>
                    {choice.isConfiguredDefault ? `${choice.label} (default)` : choice.label}
                  </option>
                ))}
              </select>
              <p className="label">
                Judges the figures the Agent checks. Your default is set in Settings.
              </p>
            </fieldset>
          )}
          {noEvaluationModel && !noModel && (
            <p className="text-xs text-base-content/70" data-testid="evaluation-model-fallback">
              No evaluation model is available, so none is requested. qcal_evaluate uses its default
              fallback (for example a vision-capable Agent model, if there is one), so which model
              judges the figures, or whether they can be judged, is not guaranteed.
            </p>
          )}

          <fieldset className="fieldset min-w-0">
            <legend className="fieldset-legend">Provenance</legend>
            <label className="choice-field text-sm">
              <input
                type="checkbox"
                className="toggle toggle-sm"
                checked={includeProvenance}
                onChange={(event) => setIncludeProvenance(event.target.checked)}
                disabled={isPending || noModel}
                aria-describedby="diagnosis-provenance-help"
              />
              Read chip-scoped parameter history &amp; lineage
            </label>
            <p id="diagnosis-provenance-help" className="label whitespace-normal">
              Turn off to diagnose from this execution alone, for comparing diagnoses with and
              without the qubits&apos; history on this chip.
            </p>
          </fieldset>

          <div
            className="rounded-md border border-primary/40 bg-primary/5 px-3 py-2 text-sm"
            data-testid="request-summary"
          >
            Will diagnose <strong>{scopeLabel}</strong> read-only with{" "}
            <strong>{resolvedModel ? resolvedModel.name : "the server's default model"}</strong>,
            thinking <strong>{thinkingLabel(effectiveThinking, modelDefault)}</strong>, evaluating
            figures with{" "}
            <strong>{evaluationSummary(resolvedEvaluationModel, noEvaluationModel)}</strong>,{" "}
            {includeProvenance ? (
              <>
                <strong>reading</strong> chip-scoped provenance
              </>
            ) : (
              <>
                <strong>without</strong> provenance
              </>
            )}
            . No task is run.
          </div>
        </div>

        <div className="modal-action">
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            onClick={close}
            disabled={isPending}
          >
            Cancel
          </button>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={submit}
            disabled={isPending || blocked}
          >
            {isPending ? (
              <span data-icon="inline-start" className="loading loading-spinner loading-xs" />
            ) : (
              <Bot data-icon="inline-start" aria-hidden="true" />
            )}
            Start diagnosis
          </button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
