"use client";

import {
  levelOfEffort,
  thinkingChoiceStore,
  type ChatThinkingChoice,
  type ChatThinkingLevel,
} from "@/lib/agentChat/chatThinking";
import {
  buildChatModelOptions,
  chatModelChoice,
  chatModelIdentityOfKey,
  hasNoChatModel,
  resolveChatModelOption,
} from "@/lib/agentChat/agentModels";
import {
  useConfiguredModelSelection,
  useStoredChoice,
  type ModelListSpec,
  type ModelListStatus,
  type ModelSelection,
} from "@/hooks/useConfiguredModelSelection";

/** `none`: the config loaded, but no chat model has its API key set in the agent runtime. */
export type ChatModelListStatus = ModelListStatus;

export type ChatModelSelection = ModelSelection;

export interface ChatThinkingSelection {
  choice: ChatThinkingChoice;
  select: (choice: ChatThinkingChoice) => void;
  /** What "auto" amounts to for the selected model, when its config says. */
  modelDefault: ChatThinkingLevel | null;
}

const CHAT_MODELS: ModelListSpec = {
  build: buildChatModelOptions,
  resolve: resolveChatModelOption,
  identityOfKey: chatModelIdentityOfKey,
  hasNone: hasNoChatModel,
  choice: chatModelChoice,
};

/** The chat model menu shared by Settings and every chat surface. */
export function useChatModelSelection(): ChatModelSelection {
  return useConfiguredModelSelection(CHAT_MODELS);
}

/** The thinking menu for a chat; remembered across chats and surfaces like the model. */
export function useChatThinkingSelection(model: ChatModelSelection): ChatThinkingSelection {
  const choice = useStoredChoice(thinkingChoiceStore);
  return {
    choice,
    select: thinkingChoiceStore.write,
    modelDefault: levelOfEffort(model.selected.reasoningEffort),
  };
}
