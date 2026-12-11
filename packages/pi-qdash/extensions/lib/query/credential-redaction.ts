/**
 * Credentials written inside text, redacted before a value leaves a tool.
 *
 * `redact` (results.ts) drops values under secret-named keys; a credential a
 * model pasted into free text, such as `Authorization: Bearer ...` in a
 * triage finding's evidence, survives it. `redactCredentials` also rewrites
 * every string, recursively, with the same patterns QDash's API applies to a
 * stored triage (`src/qdash/api/services/triage_tool_trace.py`), so a report
 * is already clean on the runtime's SSE stream, not only once stored. The
 * shared cases in `tests/fixtures/credential-redaction-cases.json` keep both
 * pattern sets in step.
 *
 * The module has no runtime dependencies, so the QDash Agent Runtime imports
 * it by path (agent-runtime/src/presentation/events.ts).
 */

export const REDACTED = "[redacted]";

const SECRET_KEY = /token|password|passwd|secret|authorization|api[_-]?key|credential|cookie/i;

/** Whether a field or argument named `key` holds a credential. */
export function isSecretKey(key: string): boolean {
  return SECRET_KEY.test(key);
}

// Group 1 is the kept prefix (the name and its separator); the value after it is replaced
// whole. A quoted value is matched to its closing quote, past escaped quotes, so spaces,
// semicolons, and \" inside it are redacted too.
const QUOTED = String.raw`(?:"(?:[^"\\\r\n]|\\.)*"?|'(?:[^'\\\r\n]|\\.)*'?)`;
const BARE = String.raw`[^\s"',;&]+`;
const SEPARATOR = String.raw`["']?\s*[:=]\s*`;

const keepPrefix = (_match: string, prefix: string): string => `${prefix}${REDACTED}`;

/**
 * Whether `token` is a Basic credential: strict base64 that decodes to UTF-8 text holding a
 * `:` (user:password). Prose such as "basic spectroscopy" decodes to nothing of the kind.
 */
function isBasicCredential(token: string): boolean {
  if (token.length % 4 !== 0) return false;
  try {
    const bytes = Uint8Array.from(atob(token), (char) => char.charCodeAt(0));
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes).includes(":");
  } catch {
    return false;
  }
}

const PATTERNS: ReadonlyArray<readonly [RegExp, (match: string, ...groups: string[]) => string]> = [
  // A URL's userinfo password: scheme://user:password@host keeps the user and the host.
  [/\b([a-z][a-z0-9+.-]*:\/\/[^\s/?#@:]+:)[^\s/?#@]+(?=@)/gi, keepPrefix],
  // A cookie header holds every cookie up to its closing quote or the end of the line.
  [new RegExp(String.raw`(\b(?:set-)?cookie${SEPARATOR})(?:${QUOTED}|[^\r\n"']+)`, "gi"), keepPrefix],
  // A Digest header's parameters (username="u", response="...") run to the end of the line.
  [
    new RegExp(
      String.raw`(\b(?:proxy-)?authorization${SEPARATOR})(?:${QUOTED}|digest\s+[^\r\n]*|(?:(?:bearer|basic|token)\s+)?${BARE})`,
      "gi",
    ),
    keepPrefix,
  ],
  [/\b(bearer\s+)[A-Za-z0-9._~+/=-]+/gi, keepPrefix],
  // A Basic credential outside a header, kept unless it decodes to user:password.
  [
    /\b(basic\s+)([A-Za-z0-9+/]+={0,2})(?![A-Za-z0-9+/=])/gi,
    (match, prefix, token) => (isBasicCredential(token) ? `${prefix}${REDACTED}` : match),
  ],
  [
    new RegExp(
      String.raw`(\b(?:x-api-key|x-qdash-token|cf-access-client-secret|cf-access-client-id)${SEPARATOR})(?:${QUOTED}|${BARE})`,
      "gi",
    ),
    keepPrefix,
  ],
  // A compound or camelCase name counts too: authToken, clientSecret, userPassword.
  [
    new RegExp(
      String.raw`(\b[A-Za-z0-9_]*(?:token|secret|password|passwd|api[_-]?key|access[_-]?key|private[_-]?key|credential)${SEPARATOR})(?:${QUOTED}|${BARE})`,
      "gi",
    ),
    keepPrefix,
  ],
];

// Provider API keys that carry no name before them, such as sk-... or sk-proj-....
const BARE_KEY_PATTERN = /\bsk-[A-Za-z0-9_-]{16,}/g;

/** `text` with credentials written inside it replaced by `[redacted]`. */
export function redactCredentialText(text: string): string {
  let out = text;
  for (const [pattern, replace] of PATTERNS) out = out.replace(pattern, replace);
  return out.replace(BARE_KEY_PATTERN, REDACTED);
}

/** `value` with secret-named keys and credentials inside every string redacted, recursively. */
export function redactCredentials<T>(value: T): T {
  const walk = (item: unknown): unknown => {
    if (typeof item === "string") return redactCredentialText(item);
    if (Array.isArray(item)) return item.map(walk);
    if (item && typeof item === "object") {
      return Object.fromEntries(
        Object.entries(item as Record<string, unknown>).map(([key, child]) => [
          key,
          isSecretKey(key) ? REDACTED : walk(child),
        ]),
      );
    }
    return item;
  };
  return walk(value) as T;
}
