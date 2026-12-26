/**
 * The default Agent configuration of the standalone executable: config/agent/*.yaml of the
 * checkout it was built from, as agent-runtime/Dockerfile copies them into the image.
 */
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { AGENT_CONFIG_DIRNAME, LEGACY_AGENT_CONFIG_DIRNAME } from "./agent-profile.ts";
import { isDirectory } from "./config-layers.ts";

const FILES = ["config.yaml", "chat.yaml", "evaluation.yaml", "classifier.yaml"] as const;

/**
 * A Bun macro (see embedded-packages.ts): the text of each default file by its name. Profiles
 * belong to a deployment and are left out.
 */
export function embeddedAgentConfig(): Record<string, string> {
  const directory = fileURLToPath(new URL("../../../config/agent/", import.meta.url));
  return Object.fromEntries(
    FILES.map((name) => [name, readFileSync(join(directory, name), "utf8")]),
  );
}

/**
 * The configuration root to read `agent/` from: `configRoot`, or, when it holds no Agent
 * configuration, a copy of the `embedded` files under `agentDir`. The copy is rewritten on
 * every start, so it always belongs to the running version; sites change it in the override layer.
 */
export function agentConfigRoot(
  configRoot: string,
  agentDir: string,
  embedded: Readonly<Record<string, string>> | undefined,
): string {
  if (
    embedded === undefined ||
    [AGENT_CONFIG_DIRNAME, LEGACY_AGENT_CONFIG_DIRNAME].some((name) =>
      isDirectory(join(configRoot, name)),
    )
  ) {
    return configRoot;
  }
  const root = join(agentDir, "default-config");
  mkdirSync(join(root, AGENT_CONFIG_DIRNAME), { recursive: true });
  for (const [name, text] of Object.entries(embedded)) {
    writeFileSync(join(root, AGENT_CONFIG_DIRNAME, name), text);
  }
  return root;
}
