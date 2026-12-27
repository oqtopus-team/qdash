/**
 * A Bun macro: `import ... with { type: "macro" }` runs this function while bundling and
 * inlines what it returns, so the compiled binary carries pi-qdash's skills (binary.ts).
 */
import { piQdashSkillsDir, readSkillFiles, type SkillFiles } from "./resources.ts";

/** The skill documents of the pi-qdash package this build uses. */
export function embeddedSkillFiles(): SkillFiles {
  return readSkillFiles(piQdashSkillsDir());
}
