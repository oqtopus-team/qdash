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
// The first two forms are a quoted value inside text that was itself quoted: \"value\".
export const QUOTED_VALUE = String.raw`(?:\\+"[^"\r\n]*"?|\\+'[^'\r\n]*'?|"(?:[^"\\\r\n]|\\.)*"?|'(?:[^'\\\r\n]|\\.)*'?)`;
// A value replaced before keeps the bracket that closes the object or array around it.
export const BARE_VALUE = String.raw`(?:\[redacted\](?=[\]}])|[^\s"',;&]+)`;
export const VALUE_SEPARATOR = String.raw`\\*["']?\s*[:=]\s*`;

// A credential's name before an array or object, which holds its values.
const NAMED_BRACKET = new RegExp(
  String.raw`\b[A-Za-z0-9_]*(?:token|secrets?|passwords?|passwd|credentials?|authorization|cookies?|(?:api[ \t_-]*|access[_-]?|private[_-]?)keys?)${VALUE_SEPARATOR}(?=[\[{])`,
  "gi",
);

/**
 * The end of the array or object at `start`, or of the text when it was cut before that. A
 * bracket inside a quoted value does not count. A quote opens a value only where one may begin,
 * so an apostrophe does not, and may be escaped, in JSON that was itself quoted.
 */
function bracketEnd(text: string, start: number): number {
  let depth = 0;
  let backslashes = 0;
  let quote: { char: string; level: number } | undefined;
  let valueMayBegin = true;
  for (let index = start; index < text.length; index += 1) {
    const char = text.charAt(index);
    if (char === "\\") {
      backslashes += 1;
      continue;
    }
    const escapes = backslashes;
    backslashes = 0;
    if (quote) {
      if (char === quote.char && (quote.level ? escapes === quote.level : escapes % 2 === 0)) quote = undefined;
      continue;
    }
    if ((char === '"' || char === "'") && valueMayBegin) {
      quote = { char, level: escapes };
    } else if (char === "[" || char === "{") {
      depth += 1;
    } else if (char === "]" || char === "}") {
      depth -= 1;
      if (depth === 0) return index + 1;
    }
    if (!/\s/.test(char)) valueMayBegin = "[{,:".includes(char);
  }
  return text.length;
}

/** `text` with every array and object under a credential's name replaced whole. */
function redactNamedBrackets(text: string): string {
  let out = "";
  let position = 0;
  NAMED_BRACKET.lastIndex = 0;
  for (let match = NAMED_BRACKET.exec(text); match; match = NAMED_BRACKET.exec(text)) {
    const start = match.index + match[0].length;
    out += text.slice(position, start) + REDACTED;
    position = bracketEnd(text, start);
    NAMED_BRACKET.lastIndex = position;
  }
  return out + text.slice(position);
}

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
  [new RegExp(String.raw`(\b(?:set-)?cookie${VALUE_SEPARATOR})(?:${QUOTED_VALUE}|[^\r\n"']+)`, "gi"), keepPrefix],
  // A Digest header's parameters (username="u", response="...") run to the end of the line.
  [
    new RegExp(
      String.raw`(\b(?:proxy-)?authorization${VALUE_SEPARATOR})(?:${QUOTED_VALUE}|digest\s+[^\r\n]*|(?:(?:bearer|basic|token)\s+)?${BARE_VALUE})`,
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
      String.raw`(\b(?:x-api-key|x-qdash-token|cf-access-client-secret|cf-access-client-id)${VALUE_SEPARATOR})(?:${QUOTED_VALUE}|${BARE_VALUE})`,
      "gi",
    ),
    keepPrefix,
  ],
  // A compound or camelCase name counts too: authToken, clientSecret, userPassword.
  [
    new RegExp(
      String.raw`(\b[A-Za-z0-9_]*(?:token|secret|password|passwd|api[_-]?key|access[_-]?key|private[_-]?key|credential)${VALUE_SEPARATOR})(?:${QUOTED_VALUE}|${BARE_VALUE})`,
      "gi",
    ),
    keepPrefix,
  ],
];

// Vendor tokens that carry no name before them, known by their prefix, also inside a longer
// identifier or right after a letter, and up to their last segment. Three prefixes also end ordinary
// words: after a letter, sk- needs a long key mixing cases and digits (task-<hex ID> has none),
// sk_test_ never counts, and hf_ needs a long first segment, a segment mixing letters and digits, or
// hyphens and capitals (chf_sweep_result_01 has none).
const BARE_KEY_PATTERN = new RegExp(
  [
    String.raw`(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{16,}|[rs]k_test_[A-Za-z0-9]{16,}[A-Za-z0-9_-]*)`,
    String.raw`sk-(?:proj|ant|svcacct|or-v1)-[A-Za-z0-9_-]{16,}`,
    String.raw`sk-(?=[a-z0-9]*[A-Z])(?=[A-Z0-9]*[a-z])(?=[A-Za-z]*[0-9])[A-Za-z0-9]{32,}`,
    String.raw`[rs]k_live_[A-Za-z0-9]{16,}[A-Za-z0-9_-]*`,
    String.raw`hf_[A-Za-z0-9]{20,}[A-Za-z0-9_-]*`,
    String.raw`hf_(?=(?:[A-Za-z0-9]+[_-])*(?=[A-Za-z]*[0-9])(?=[0-9]*[A-Za-z])[A-Za-z0-9]{8}|[A-Za-z0-9_]*-[A-Za-z0-9_-]*[A-Z]|[a-z0-9_]*[A-Z][A-Za-z0-9_]*-)[A-Za-z0-9_-]{20,}`,
    String.raw`gh[pousr]_[A-Za-z0-9]{20,}[A-Za-z0-9_-]*`,
    String.raw`github_pat_[A-Za-z0-9_]{20,}`,
    String.raw`glpat-[A-Za-z0-9_-]{16,}`,
    String.raw`AIza[A-Za-z0-9_-]{20,}`,
    String.raw`npm_[A-Za-z0-9]{20,}[A-Za-z0-9_-]*`,
    String.raw`xox[a-z]-[A-Za-z0-9-]{10,}`,
    String.raw`(?:AKIA|ASIA)[A-Z0-9]{16}`,
  ].join("|"),
  "g",
);

/** `text` with credentials written inside it replaced by `[redacted]`. */
export function redactCredentialText(text: string): string {
  let out = redactNamedBrackets(text);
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
