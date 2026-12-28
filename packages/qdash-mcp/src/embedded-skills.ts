/**
 * A Bun macro: `import ... with { type: "macro" }` runs this function while bundling and
 * inlines what it returns, so the compiled binary carries pi-qdash's skills (binary.ts).
 */
import { piQdashSkillsDir, readSkills, type SkillSource } from "./resources.ts";

/** The skills of the pi-qdash package this build uses. */
export function embeddedSkills(): SkillSource {
  return readSkills(piQdashSkillsDir());
}
