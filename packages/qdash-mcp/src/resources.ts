/**
 * pi-qdash's skills as MCP resources: `qdash://skills/<skill>` is a skill's `SKILL.md`, and
 * `qdash://skills/<skill>/<path>` another Markdown document of it (such as a reference). The
 * documents are indexed and read once, when the server starts, from regular files under the
 * skills directory; a read only looks a URI up in that index, so no request names a path.
 */
import { lstatSync, readFileSync, readdirSync, realpathSync } from "node:fs";
import { dirname, join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";

import type { ReadResourceResult, Resource } from "@modelcontextprotocol/sdk/types.js";

export const SKILL_URI_PREFIX = "qdash://skills/";
const MARKDOWN = "text/markdown";
// One URI path segment: no separators, no dot segments, nothing a client could misread.
const SEGMENT = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;
// A skill holds a handful of documents; these bounds only stop a broken tree from loading.
const MAX_DEPTH = 4;
const MAX_DOCUMENT_BYTES = 512 * 1024;

interface SkillDocument {
  readonly resource: Resource;
  readonly text: string;
}

export interface SkillResources {
  readonly resources: readonly Resource[];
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

/** Regular Markdown files under `directory`, as paths relative to `root`; symlinks are skipped. */
function markdownFiles(root: string, directory: string, depth: number): string[] {
  if (depth > MAX_DEPTH) return [];
  const files: string[] = [];
  for (const entry of readdirSync(directory, { withFileTypes: true }).sort((a, b) =>
    a.name.localeCompare(b.name),
  )) {
    if (!SEGMENT.test(entry.name)) continue;
    const path = join(directory, entry.name);
    const stat = lstatSync(path);
    if (stat.isSymbolicLink()) continue;
    if (stat.isDirectory()) files.push(...markdownFiles(root, path, depth + 1));
    else if (stat.isFile() && entry.name.endsWith(".md") && stat.size <= MAX_DOCUMENT_BYTES) {
      files.push(relative(root, path));
    }
  }
  return files;
}

/** Sort key of a document path: by skill, its SKILL.md first, then its other documents. */
function listingKey(path: string): string {
  const [skill, ...rest] = path.split(sep);
  const main = rest.length === 1 && rest[0] === "SKILL.md";
  return `${skill}/${main ? "0" : "1"}/${rest.join("/")}`;
}

/** Index the skills under `skillsDir` (default: pi-qdash's). */
export function loadSkillResources(skillsDir: string = piQdashSkillsDir()): SkillResources {
  const root = realpathSync(skillsDir);
  const documents = new Map<string, SkillDocument>();
  const paths = markdownFiles(root, root, 0).sort((a, b) =>
    listingKey(a).localeCompare(listingKey(b)),
  );
  for (const path of paths) {
    const segments = path.split(sep);
    const [skill, ...rest] = segments;
    // Only documents of a skill directory; loose files at the root belong to no skill.
    if (!skill || rest.length === 0) continue;
    const isSkill = rest.length === 1 && rest[0] === "SKILL.md";
    const uri = isSkill
      ? `${SKILL_URI_PREFIX}${skill}`
      : `${SKILL_URI_PREFIX}${segments.join("/")}`;
    const text = readFileSync(join(root, path), "utf8");
    const meta = isSkill ? frontMatter(text) : {};
    documents.set(uri, {
      text,
      resource: {
        uri,
        name: isSkill ? (meta.name ?? skill) : `${skill}/${rest.join("/")}`,
        title: isSkill
          ? `QDash skill: ${meta.name ?? skill}`
          : `QDash skill ${skill}: ${rest.join("/")}`,
        ...(meta.description ? { description: meta.description } : {}),
        mimeType: MARKDOWN,
      },
    });
  }
  return {
    resources: [...documents.values()].map((document) => document.resource),
    read(uri) {
      const document = documents.get(uri);
      if (!document) return undefined;
      return { contents: [{ uri, mimeType: MARKDOWN, text: document.text }] };
    },
  };
}
