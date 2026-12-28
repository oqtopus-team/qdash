/**
 * pi-qdash's skills as MCP resources: `qdash://skills/<skill>` is a skill's `SKILL.md`, and
 * `qdash://skills/<skill>/<path>` another Markdown document of it (such as a reference). The
 * documents are indexed and read once, when the server starts, from regular files under the
 * skills directory; a read only looks a URI up in that index, so no request names a path.
 * The same documents also answer to the `skill://` URIs of the skills' entries
 * (skill-entries.ts), which `resources/list` leaves to `skills/list`.
 * The compiled binary carries the same files instead of a directory (embedded-skills.ts).
 */
import { lstatSync, readFileSync, readdirSync, realpathSync } from "node:fs";
import { dirname, join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";

import type { ReadResourceResult, Resource } from "@modelcontextprotocol/sdk/types.js";

import {
  PATH_SEGMENT,
  SKILL_ENTRY_URI_PREFIX,
  SKILL_FILE,
  SKILL_RESULT_FIELDS,
  skillEntry,
  type SkillEntry,
} from "./skill-entries.ts";

export const SKILL_URI_PREFIX = "qdash://skills/";
const MARKDOWN = "text/markdown";
// A skill holds a handful of documents; these bounds only stop a broken tree from loading.
const MAX_DEPTH = 4;
const MAX_DOCUMENT_BYTES = 512 * 1024;

/** Skill documents by path relative to the skills directory, with `/` separators. */
export type SkillFiles = Readonly<Record<string, string>>;

/** What a skills directory holds, as far as this server loads it. */
export interface SkillSource {
  readonly files: SkillFiles;
  /**
   * The skills with something `files` leaves out. An entry must name every file of its skill,
   * so these are offered as `qdash://` resources only.
   */
  readonly incomplete: readonly string[];
}

interface SkillDocument {
  readonly resource: Resource;
  readonly text: string;
}

export interface SkillResources {
  readonly resources: readonly Resource[];
  /** The skills as the Skills over MCP extension lists them; `read` answers their URIs too. */
  readonly skills: readonly SkillEntry[];
  read(uri: string): ReadResourceResult | undefined;
}

/** The skills directory of the installed pi-qdash package. */
export function piQdashSkillsDir(): string {
  return join(
    dirname(fileURLToPath(import.meta.resolve("@oqtopus-team/pi-qdash/package.json"))),
    "skills",
  );
}

/** The `name:` and `description:` of a skill's front matter, when it has them. */
function frontMatter(text: string): { name?: string; description?: string } {
  const match = /^---\r?\n([\s\S]*?)\r?\n---/.exec(text);
  if (!match?.[1]) return {};
  const field = (key: string) => {
    const line = new RegExp(`^${key}:\\s*(.+)$`, "m").exec(match[1] ?? "");
    return line?.[1]?.trim().replace(/^(["'])(.*)\1$/, "$2");
  };
  const name = field("name");
  const description = field("description");
  return { ...(name ? { name } : {}), ...(description ? { description } : {}) };
}

// Long enough for a heading and a sentence; a listing entry, not the document.
const MAX_DESCRIPTION_LENGTH = 200;

function clipped(text: string): string {
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length <= MAX_DESCRIPTION_LENGTH
    ? flat
    : `${flat.slice(0, MAX_DESCRIPTION_LENGTH - 1).trimEnd()}…`;
}

/**
 * A listing description of a Markdown document without front matter: its first `#` heading,
 * then the first sentence of its first prose paragraph. Front matter, comments, code, lists,
 * tables, and quotes are skipped.
 */
export function markdownDescription(text: string): string | undefined {
  const body = text
    .replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n?/, "")
    .replace(/<!--[\s\S]*?(?:-->|$)/g, "")
    .replace(/^ {0,3}(```|~~~)[\s\S]*?(?:^ {0,3}\1.*$|(?![\s\S]))/gm, "");
  const lines = body.split(/\r?\n/);
  const heading = lines
    .map((line) => /^#\s+(.+?)\s*#*\s*$/.exec(line)?.[1])
    .find((title) => title !== undefined);
  const paragraph: string[] = [];
  for (const line of lines) {
    const trimmed = line.trim();
    // An indented code block (four spaces or a tab) is code, not prose.
    const prose =
      trimmed.length > 0 &&
      !/^( {4}|\t)/.test(line) &&
      !/^(#|[-*+]\s|\d+[.)]\s|\||>|<)/.test(trimmed);
    if (prose) paragraph.push(trimmed);
    else if (paragraph.length > 0) break;
  }
  const first = paragraph.join(" ");
  const sentence = /^(.+?[.!?])(?:\s|$)/.exec(first)?.[1] ?? first;
  const parts = [heading, sentence].filter((part): part is string => Boolean(part?.trim()));
  return parts.length > 0 ? clipped(parts.join(": ")) : undefined;
}

/**
 * Regular Markdown files under `directory`, as paths relative to `root`. The path of anything
 * else, such as a symlink, a script, or a document out of bounds, is added to `skipped`.
 */
function markdownFiles(
  root: string,
  directory: string,
  depth: number,
  skipped: string[],
): string[] {
  // Before the directory is read: one out of bounds may be unreadable, which must not throw.
  if (depth > MAX_DEPTH) {
    skipped.push(relative(root, directory));
    return [];
  }
  const files: string[] = [];
  for (const entry of readdirSync(directory, { withFileTypes: true }).sort((a, b) =>
    a.name.localeCompare(b.name),
  )) {
    const path = join(directory, entry.name);
    const stat = lstatSync(path);
    if (!PATH_SEGMENT.test(entry.name)) {
      skipped.push(relative(root, path));
    } else if (stat.isDirectory()) {
      files.push(...markdownFiles(root, path, depth + 1, skipped));
    } else if (stat.isFile() && entry.name.endsWith(".md") && stat.size <= MAX_DOCUMENT_BYTES) {
      files.push(relative(root, path));
    } else {
      skipped.push(relative(root, path));
    }
  }
  return files;
}

/** Sort key of a document path: by skill, its SKILL.md first, then its other documents. */
function listingKey(path: string): string {
  const [skill, ...rest] = path.split("/");
  const main = rest.length === 1 && rest[0] === "SKILL.md";
  return `${skill}/${main ? "0" : "1"}/${rest.join("/")}`;
}

/** Read the Markdown documents under `skillsDir`. */
export function readSkills(skillsDir: string): SkillSource {
  const root = realpathSync(skillsDir);
  const skipped: string[] = [];
  const files = Object.fromEntries(
    markdownFiles(root, root, 0, skipped).map((path) => [
      path.split(sep).join("/"),
      readFileSync(join(root, path), "utf8"),
    ]),
  );
  return { files, incomplete: [...new Set(skipped.map((path) => path.split(sep)[0] ?? ""))] };
}

/** Index the skills under `skillsDir` (default: pi-qdash's). */
export function loadSkillResources(skillsDir: string = piQdashSkillsDir()): SkillResources {
  return skillResources(readSkills(skillsDir));
}

/** Index the skills of `source`. */
export function skillResources({ files, incomplete }: SkillSource): SkillResources {
  const documents = new Map<string, SkillDocument>();
  const filesBySkill = new Map<string, Map<string, string>>();
  const entries = Object.entries(files).sort(([a], [b]) =>
    listingKey(a).localeCompare(listingKey(b)),
  );
  for (const [path, text] of entries) {
    const segments = path.split("/");
    const [skill, ...rest] = segments;
    // Only documents of a skill directory; loose files at the root belong to no skill.
    if (!skill || rest.length === 0) continue;
    const skillFiles = filesBySkill.get(skill) ?? new Map<string, string>();
    filesBySkill.set(skill, skillFiles.set(rest.join("/"), text));
    const isSkill = rest.length === 1 && rest[0] === SKILL_FILE;
    const uri = isSkill
      ? `${SKILL_URI_PREFIX}${skill}`
      : `${SKILL_URI_PREFIX}${segments.join("/")}`;
    const meta = isSkill ? frontMatter(text) : {};
    const description = isSkill ? meta.description : markdownDescription(text);
    documents.set(uri, {
      text,
      resource: {
        uri,
        name: isSkill ? (meta.name ?? skill) : `${skill}/${rest.join("/")}`,
        title: isSkill
          ? `QDash skill: ${meta.name ?? skill}`
          : `QDash skill ${skill}: ${rest.join("/")}`,
        ...(description ? { description } : {}),
        mimeType: MARKDOWN,
      },
    });
  }
  const skills: SkillEntry[] = [];
  const entryTexts = new Map<string, string>();
  for (const [skill, skillFiles] of filesBySkill) {
    const entry = incomplete.includes(skill) ? undefined : skillEntry(skill, skillFiles);
    if (!entry) continue;
    skills.push(entry);
    for (const [path, text] of skillFiles) {
      entryTexts.set(`${SKILL_ENTRY_URI_PREFIX}${skill}/${path}`, text);
    }
  }
  return {
    resources: [...documents.values()].map((document) => document.resource),
    skills,
    read(uri) {
      const entryText = entryTexts.get(uri);
      if (entryText !== undefined) {
        const contents = [{ uri, mimeType: MARKDOWN, text: entryText }];
        return { ...SKILL_RESULT_FIELDS, contents };
      }
      const document = documents.get(uri);
      if (!document) return undefined;
      return { contents: [{ uri, mimeType: MARKDOWN, text: document.text }] };
    },
  };
}
