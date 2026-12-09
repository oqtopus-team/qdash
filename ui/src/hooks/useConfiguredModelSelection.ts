import { useMemo, useSyncExternalStore } from "react";

import { useGetAgentConfig } from "@/client/agent/agent";
import { modelIdentity, type ModelOption } from "@/lib/agentChat/agentModels";
import type { AgentConfigResponse } from "@/schemas";
import type { StoredChoice } from "@/lib/storedChoice";

/** `none`: the config loaded, but no model of the list has its API key set in the agent runtime. */
export type ModelListStatus = "loading" | "error" | "ready" | "none";

export interface ModelSelection {
  /** The models whose API key is set, default first. */
  options: ModelOption[];
  /** The model the next request goes to. */
  selected: ModelOption;
  select: (key: string) => void;
  status: ModelListStatus;
  /** The `provider:name` of a remembered model the current config no longer offers. */
  unavailableModel: string | null;
}

/** How one model list of the Agent config is read and remembered. */
export interface ModelListSpec {
  build: (config: AgentConfigResponse | null) => ModelOption[];
  resolve: (options: ModelOption[], key: string) => ModelOption;
  identityOfKey: (key: string) => string | null;
  hasNone: (options: ModelOption[]) => boolean;
  choice: StoredChoice<string>;
}

export function useStoredChoice<T extends string>(store: StoredChoice<T>): T {
  return useSyncExternalStore(store.subscribe, store.read, () => store.initial);
}

/**
 * A model menu over one list of the Agent config, remembered across surfaces.
 *
 * The config is fetched again whenever a surface mounts, the window regains
 * focus, or the network reconnects, so a list changed by a redeploy shows up
 * without a manual reload. The server lists only models whose API key the agent
 * runtime has, and the default is the first of them. A remembered model the list
 * no longer offers falls back to that default instead of being sent.
 */
export function useConfiguredModelSelection(spec: ModelListSpec): ModelSelection {
  const { build, resolve, identityOfKey, hasNone, choice } = spec;
  const { data, isError } = useGetAgentConfig({
    query: {
      staleTime: 0,
      refetchOnMount: "always",
      refetchOnWindowFocus: "always",
      refetchOnReconnect: "always",
    },
  });
  const config = data?.data ?? null;
  const storedKey = useStoredChoice(choice);
  const options = useMemo(() => build(config), [build, config]);
  const selected = resolve(options, storedKey);
  const status: ModelListStatus = config
    ? hasNone(options)
      ? "none"
      : "ready"
    : isError
      ? "error"
      : "loading";
  // A remembered model that became the default is still the one that answers.
  const storedIdentity = identityOfKey(storedKey);
  const selectedIdentity = selected.resolvedModel ? modelIdentity(selected.resolvedModel) : null;
  const unavailableModel =
    status === "ready" && storedIdentity !== null && storedIdentity !== selectedIdentity
      ? storedIdentity
      : null;
  return { options, selected, select: choice.write, status, unavailableModel };
}
