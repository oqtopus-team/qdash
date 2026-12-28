/**
 * Skills as the Skills over MCP extension (SEP-2640) describes them: an entry per skill with
 * its front matter and the URI, digest, and size of each of its files, which a host verifies
 * what it reads against. `skill://<skill>/SKILL.md` names a skill, and `skill://<skill>/<path>`
 * another file of it. A skill that breaks a rule gets no entry, rather than an altered one.
 */
import { createHash } from "node:crypto";

import { isScalar, parseDocument, visit, type Document } from "yaml";

export const SKILLS_EXTENSION = "io.modelcontextprotocol/skills";
export const SKILL_ENTRY_URI_PREFIX = "skill://";
export const SKILL_FILE = "SKILL.md";
/** One URI path segment: no separators, no dot segments, nothing a client could misread. */
export const PATH_SEGMENT = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;

/**
 * What every result about skills carries besides its content. The skills are fixed while the
 * server runs, so `ttlMs` only bounds how long a client keeps those of a replaced server. They
 * are read with a caller's credentials: no shared caching.
 */
export const SKILL_RESULT_FIELDS = {
  resultType: "complete",
  ttlMs: 300_000,
  cacheScope: "private",
} as const;

// The rules of the Agent Skills specification (https://agentskills.io/specification).
const SKILL_NAME = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const MAX_NAME_LENGTH = 64;
const MAX_DESCRIPTION_LENGTH = 1024;
const MAX_COMPATIBILITY_LENGTH = 500;
// The lines between an opening `---` and the first closing one, of which there may be none.
const FRONT_MATTER = /^---[ \t]*\r?\n((?:(?!---[ \t]*(?:\r?\n|$))[^\n]*\n)*)---[ \t]*(?:\r?\n|$)/;

/** One file of a skill, as `resources/read` returns it. */
export interface SkillFileEntry {
  readonly uri: string;
  /** `sha256:` and 64 lowercase hex digits, over the file's UTF-8 bytes. */
  readonly digest: string;
  /** The length of the file in UTF-8 bytes. */
  readonly size: number;
}

/** Every field of a skill's front matter, as JSON. */
export interface SkillFrontMatter {
  readonly name: string;
  readonly description: string;
  readonly [field: string]: unknown;
}

/** A skill as `skills/list` and `skills/get` return it. */
export interface SkillEntry {
  /** The URI of its `SKILL.md`. */
  readonly uri: string;
  readonly frontmatter: SkillFrontMatter;
  /** All of its files, `SKILL.md` included. */
  readonly resources: readonly SkillFileEntry[];
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return (
    typeof value === "object" && value !== null && Object.getPrototypeOf(value) === Object.prototype
  );
}

/**
 * Whether JSON carries `value` unchanged: not a non-finite number, an integer a double cannot
 * hold, a date, or a value that contains itself (`ancestors` are the values it is part of).
 */
function isJsonValue(value: unknown, ancestors: readonly unknown[] = []): boolean {
  if (value === null || typeof value === "string" || typeof value === "boolean") return true;
  if (typeof value === "number") {
    if (Object.is(value, -0)) return false;
    return Number.isInteger(value) ? Number.isSafeInteger(value) : Number.isFinite(value);
  }
  if ((!Array.isArray(value) && !isPlainObject(value)) || ancestors.includes(value)) return false;
  return Object.values(value).every((item) => isJsonValue(item, [...ancestors, value]));
}

/** Whether every mapping key is a string; JavaScript would turn `1` into `"1"`, or merge both. */
function hasStringKeys(document: Document): boolean {
  let valid = true;
  visit(document, {
    Pair(_index, { key }) {
      if (isScalar(key) && typeof key.value === "string") return undefined;
      valid = false;
      return visit.BREAK;
    },
  });
  return valid;
}

function isText(value: unknown, maxLength = Number.POSITIVE_INFINITY): value is string {
  return typeof value === "string" && value.trim() !== "" && [...value].length <= maxLength;
}

function isFrontMatter(fields: unknown): fields is SkillFrontMatter {
  if (!isPlainObject(fields) || !isJsonValue(fields)) return false;
  const { name, description, license, compatibility, metadata } = fields;
  const allowedTools = fields["allowed-tools"];
  return (
    isText(name, MAX_NAME_LENGTH) &&
    SKILL_NAME.test(name) &&
    isText(description, MAX_DESCRIPTION_LENGTH) &&
    (license === undefined || isText(license)) &&
    (allowedTools === undefined || isText(allowedTools)) &&
    (compatibility === undefined || isText(compatibility, MAX_COMPATIBILITY_LENGTH)) &&
    (metadata === undefined ||
      (isPlainObject(metadata) &&
        Object.values(metadata).every((value) => typeof value === "string")))
  );
}

/** The front matter of `text`, or undefined when it is not one a skill may have. */
function skillFrontMatter(text: string): SkillFrontMatter | undefined {
  const yaml = FRONT_MATTER.exec(text)?.[1];
  if (yaml === undefined) return undefined;
  const document = parseDocument(yaml);
  // Duplicate keys are errors; an unknown tag, whose value would be altered, is a warning.
  if (document.errors.length > 0 || document.warnings.length > 0) return undefined;
  if (!hasStringKeys(document)) return undefined;
  let fields: unknown;
  try {
    fields = document.toJS();
  } catch {
    // An alias without its anchor, or too many of them.
    return undefined;
  }
  return isFrontMatter(fields) ? fields : undefined;
}

/**
 * The entry of `skill`, whose `files` are texts by path relative to its directory. Undefined
 * when the extension does not allow it as a skill: a path is not canonical, or its `SKILL.md`
 * is missing or has no valid front matter whose `name` is the directory's.
 */
export function skillEntry(
  skill: string,
  files: ReadonlyMap<string, string>,
): SkillEntry | undefined {
  const paths = [...files.keys()];
  if (!paths.every((path) => path.split("/").every((segment) => PATH_SEGMENT.test(segment)))) {
    return undefined;
  }
  const frontmatter = skillFrontMatter(files.get(SKILL_FILE) ?? "");
  if (frontmatter?.name !== skill) return undefined;
  const root = `${SKILL_ENTRY_URI_PREFIX}${skill}/`;
  return {
    uri: `${root}${SKILL_FILE}`,
    frontmatter,
    resources: [...files].map(([path, text]) => ({
      uri: `${root}${path}`,
      digest: `sha256:${createHash("sha256").update(text, "utf8").digest("hex")}`,
      size: Buffer.byteLength(text, "utf8"),
    })),
  };
}
