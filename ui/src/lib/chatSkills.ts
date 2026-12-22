/**
 * Skills invoked from the chat composer. A message that starts with
 * `/skill:<name>` runs that skill: the agent runtime replaces the command with
 * the skill's instructions and keeps the rest of the message as its arguments.
 */

/** What a message starts with to invoke a skill, as pi spells it. */
const SKILL_COMMAND_PREFIX = "/skill:";

/** A skill the runtime has loaded, as the composer offers it. */
export interface ChatSkill {
  name: string;
  description?: string;
}

/** A `/command` being typed: the skill name typed so far and where the command sits. */
export interface SkillToken {
  query: string;
  /** Where the command starts in the text (its `/`). */
  start: number;
  /** Where the command ends: the first whitespace after it, or the end of the text. */
  end: number;
}

const LEADING_SKILL_COMMAND = /^\/skill:\S/;

/**
 * The skill command the caret is in, or null when it is in none. A command is a `/`
 * at the start of the text or after whitespace, optionally `skill:`, then the name with
 * no whitespace yet; a space or line break after it starts its arguments. Only one skill
 * runs per message, so once the text starts with `/skill:<name>`, a later `/` is text.
 */
export function skillToken(value: string, caret: number = value.length): SkillToken | null {
  const before = value.slice(0, caret);
  const match = /(^|\s)\/(?:skill:)?(\S*)$/.exec(before);
  if (!match) return null;
  const start = match.index + match[1].length;
  if (start > 0 && LEADING_SKILL_COMMAND.test(value)) return null;
  const end = caret + (/^\S*/.exec(value.slice(caret))?.[0].length ?? 0);
  return { query: match[2], start, end };
}

/**
 * The text with a picked skill in place of the command being typed, and where the caret
 * goes. The runtime runs a skill only when the message starts with `/skill:<name>`, so a
 * command typed later in the text moves to the start, on its own line, and the rest of
 * the text becomes its arguments.
 */
export function applySkill(
  value: string,
  token: SkillToken,
  name: string,
): { value: string; caret: number } {
  const invocation = skillInvocation(name);
  const after = value.slice(token.end).replace(/^[ \t]+/, "");
  const before = value.slice(0, token.start).replace(/[ \t]+$/, "");
  if (!before.trim()) {
    return { value: `${invocation}${after}`, caret: invocation.length };
  }
  const head = `${invocation.trimEnd()}\n`;
  const joined = after && !/\s$/.test(before) && !/^\s/.test(after) ? " " : "";
  return {
    value: `${head}${before}${joined}${after}`,
    caret: head.length + before.length + joined.length,
  };
}

/**
 * Skills that match the query, case-insensitively: names that start with it,
 * then names that contain it, then descriptions that contain it. An empty query
 * lists every skill in the order given.
 */
export function matchSkills(skills: readonly ChatSkill[], query: string): ChatSkill[] {
  const q = query.toLowerCase();
  if (!q) return [...skills];
  const prefix: ChatSkill[] = [];
  const inName: ChatSkill[] = [];
  const inDescription: ChatSkill[] = [];
  for (const skill of skills) {
    const name = skill.name.toLowerCase();
    if (name.startsWith(q)) prefix.push(skill);
    else if (name.includes(q)) inName.push(skill);
    else if (skill.description?.toLowerCase().includes(q)) inDescription.push(skill);
  }
  return [...prefix, ...inName, ...inDescription];
}

/** The text that invokes a skill, with a trailing space for its arguments. */
export function skillInvocation(name: string): string {
  return `${SKILL_COMMAND_PREFIX}${name} `;
}
