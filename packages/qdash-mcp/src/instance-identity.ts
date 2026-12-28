/**
 * Which QDash an MCP server serves, so an agent connected to several of them can tell them
 * apart: the deployment's environment name (its `ENV`), its web address, and the caller's
 * project. It is part of the server's `initialize` answer and is also served as the
 * `qdash://environment` resource. Values that could add lines to the instructions or carry a
 * credential are left out.
 */
import type { Resource } from "@modelcontextprotocol/sdk/types.js";

import type { SkillResources } from "./resources.ts";

export const ENVIRONMENT_URI = "qdash://environment";
export const MAX_ENVIRONMENT_LENGTH = 128;
const JSON_TYPE = "application/json";
// Control and invisible format characters, and the Unicode line and paragraph separators.
const UNPRINTABLE = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u;

/**
 * The environment name in `raw`, without the spaces around it: one short line of visible text.
 * Blank is unset, not invalid. The check comes before the spaces are removed, because `trim()`
 * would also remove line breaks and tabs and so accept a value that has them at its ends.
 */
export function parseEnvironmentName(raw: string | undefined): {
  readonly environment?: string;
  readonly invalid: boolean;
} {
  if (raw === undefined) return { invalid: false };
  if (UNPRINTABLE.test(raw)) return { invalid: true };
  const environment = raw.replace(/^ +| +$/g, "");
  if (environment.trim() === "") return { invalid: false };
  if (environment.length > MAX_ENVIRONMENT_LENGTH) return { invalid: true };
  return { environment, invalid: false };
}

/** Whether `value` is an http(s) URL without credentials, which fetch would refuse. */
export function isHttpUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return /^https?:$/.test(url.protocol) && url.username === "" && url.password === "";
  } catch {
    return false;
  }
}

/**
 * Whether `value` can be the web UI address shown to a client: an http(s) URL, with a path
 * prefix or not, that has nothing a credential may be in (user, query, fragment).
 */
export function isWebUrl(value: string): boolean {
  // The URL parser drops line breaks, so a parsed URL alone does not prove a single line. An
  // empty query or fragment is refused too: a path appended to it would not be a path.
  return isHttpUrl(value) && !UNPRINTABLE.test(value) && !/[?#]/.test(value);
}

/** What identifies the QDash a server serves; every field is safe to show. */
export interface InstanceIdentity {
  readonly environment?: string;
  readonly webUrl?: string;
  readonly projectId?: string;
}

/** The fields of `source` that can be shown, each passed through `scrub`. */
export function instanceIdentity(
  source: InstanceIdentity,
  scrub: (text: string) => string = (text) => text,
): InstanceIdentity {
  const { environment } = parseEnvironmentName(source.environment);
  const webUrl = source.webUrl?.trim();
  const projectId = source.projectId?.trim();
  return {
    ...(environment ? { environment: scrub(environment) } : {}),
    ...(webUrl && isWebUrl(webUrl) ? { webUrl: scrub(webUrl) } : {}),
    ...(projectId && !UNPRINTABLE.test(projectId) ? { projectId: scrub(projectId) } : {}),
  };
}

/** One line naming the connected QDash, or null when nothing identifies it. */
export function identityLine({ environment, webUrl, projectId }: InstanceIdentity): string | null {
  const [name, ...details] = [
    environment,
    webUrl,
    projectId ? `project: ${projectId}` : undefined,
  ].filter((part) => part !== undefined);
  if (name === undefined) return null;
  return `Connected QDash instance: ${name}${details.length > 0 ? ` (${details.join(", ")})` : ""}.`;
}

/** What `qdash://environment` returns. */
export interface EnvironmentMetadata extends InstanceIdentity {
  readonly writesEnabled: boolean;
  readonly codeMode: boolean;
}

/** `skills` with the `qdash://environment` resource listed first. */
export function withEnvironmentResource(
  skills: SkillResources,
  metadata: EnvironmentMetadata,
): SkillResources {
  const resource: Resource = {
    uri: ENVIRONMENT_URI,
    name: "environment",
    title: "Connected QDash environment",
    description:
      "Which QDash this server serves (environment, web address, project) and whether writes and Code Mode are on.",
    mimeType: JSON_TYPE,
  };
  const text = JSON.stringify(metadata, null, 2);
  return {
    resources: [resource, ...skills.resources],
    skills: skills.skills,
    read(uri) {
      if (uri === ENVIRONMENT_URI) return { contents: [{ uri, mimeType: JSON_TYPE, text }] };
      return skills.read(uri);
    },
  };
}
