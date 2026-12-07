"use client";

import {
  buildEvaluationModelOptions,
  evaluationModelChoice,
  evaluationModelIdentityOfKey,
  hasNoEvaluationModel,
  resolveEvaluationModelOption,
} from "@/lib/agentChat/agentModels";
import {
  useConfiguredModelSelection,
  type ModelListSpec,
  type ModelSelection,
} from "@/hooks/useConfiguredModelSelection";

const EVALUATION_MODELS: ModelListSpec = {
  build: buildEvaluationModelOptions,
  resolve: resolveEvaluationModelOption,
  identityOfKey: evaluationModelIdentityOfKey,
  hasNone: hasNoEvaluationModel,
  choice: evaluationModelChoice,
};

/**
 * The default evaluation model chosen in Settings, which every evaluation request
 * starts from. A request may pick another model for itself without changing it.
 */
export function useEvaluationModelSelection(): ModelSelection {
  return useConfiguredModelSelection(EVALUATION_MODELS);
}
