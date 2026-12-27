import type { CodeModeOptions } from "./code-mode.ts";
import type { SkillResources } from "./resources.ts";

/** What the compiled binary embeds; from source, each is read from the installed packages. */
export interface ServerAssets {
  readonly skills?: SkillResources;
  readonly codeMode?: Pick<CodeModeOptions, "loadWasm" | "workerUrl">;
}
