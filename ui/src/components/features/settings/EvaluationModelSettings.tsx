"use client";

import { Cpu } from "lucide-react";

import { SelectedLabel } from "@/components/ui/SelectedLabel";
import { useEvaluationModelSelection } from "@/hooks/useEvaluationModelSelection";

/** The default evaluation model, which every evaluation request starts from. */
export function EvaluationModelSettings() {
  const { options, selected, select, status, unavailableModel } = useEvaluationModelSelection();
  const effective = selected.resolvedModel;
  const canSwitch = status === "ready" && options.length > 1;

  return (
    <>
      <div className="flex flex-col gap-3">
        <label className="text-sm font-medium" htmlFor="agent-evaluation-model">
          Default evaluation model
        </label>
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <select
            id="agent-evaluation-model"
            className="select select-bordered w-full sm:max-w-md"
            value={selected.key}
            onChange={(event) => select(event.target.value)}
            disabled={!canSwitch}
            aria-describedby="agent-evaluation-model-help"
          >
            <SelectedLabel />
            {options.map((option) => (
              <option key={option.key} value={option.key}>
                {option.isConfiguredDefault && status === "ready"
                  ? `${option.label} (default)`
                  : option.label}
              </option>
            ))}
          </select>
          {effective && (
            <div className="badge badge-neutral gap-1 w-fit">
              <Cpu className="h-3 w-3" />
              {effective.provider}
            </div>
          )}
        </div>
        <p id="agent-evaluation-model-help" className="text-sm text-base-content/60">
          {status === "loading"
            ? "Loading the configured evaluation models…"
            : status === "error"
              ? "Could not load the evaluation models. Evaluations use the configured default model."
              : status === "none"
                ? "No evaluation model is available: none of the models in evaluation_models has its API key set. An operator sets one in .env and recreates the agent-runtime container."
                : options.length > 1
                  ? "New evaluations judge figures with this model. You can still pick another model for a single request. The choices come from evaluation_models in evaluation.yaml."
                  : "Only one evaluation model is available, so there is nothing to switch to. An operator can offer more by adding entries to evaluation_models in evaluation.yaml."}
        </p>
        {unavailableModel && (
          <div role="status" className="alert alert-warning alert-soft text-sm">
            <span>
              Your previous choice, <span className="font-mono">{unavailableModel}</span>, is no
              longer available. Evaluations use {selected.label} instead.
            </span>
          </div>
        )}
      </div>

      <div className="bg-base-100 rounded-lg p-4">
        <div className="text-xs font-medium text-base-content/50 mb-2">
          Model for new evaluations
        </div>
        <div className="font-mono text-sm break-all">
          {effective ? `${effective.provider}:${effective.name}` : selected.label}
        </div>
      </div>
    </>
  );
}
