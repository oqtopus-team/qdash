/**
 * Credentials in the text of a feedback report, redacted before its user reviews it, before it
 * is drafted, and before it is sent. On top of the named credentials `redactCredentialText`
 * finds, a report loses tokens recognizable by their shape and the connection's own secrets.
 *
 * QDash applies the same patterns before it stores a report
 * (`src/qdash/api/services/forum/agent_feedback.py`); the shared cases in
 * `tests/fixtures/feedback-redaction-cases.json` keep the two in step.
 */
import { scrubSecrets } from "../connection/connection-secrets.js";
import {
  BARE_VALUE,
  QUOTED_VALUE,
  REDACTED,
  redactCredentialText,
  VALUE_SEPARATOR,
} from "../query/credential-redaction.js";

// Up to the end of the text when the block was cut before its END line.
const PEM_BLOCK = /-----BEGIN [A-Z0-9 ]+-----[\s\S]*?(?:-----END [A-Z0-9 ]+-----|$)/g;
// `API key:` and `api_keys=` in any spelling. Under a quoted name, as in JSON, one value follows;
// `redactCredentialText` already replaced an array. Otherwise every value of a list on the line
// goes, each with a label of its own if it has one: a comma continues the list, and after the
// plural also "and", "or", or "&". The list stops before the next credential's name, a semicolon,
// a line break, or a space alone. A word right after a comma goes too, as it may be a key.
const VALUE = `(?:${QUOTED_VALUE}|${BARE_VALUE})`;
const NEXT_CREDENTIAL = String.raw`["']?[A-Za-z0-9_-]*(?:api[ \t_-]*keys?|token|secret|password|passwd|access[_-]?key|private[_-]?key|credential|authorization|cookie)${VALUE_SEPARATOR}`;
const ITEM = String.raw`(?!${NEXT_CREDENTIAL})(?:["']?[A-Za-z0-9_-]+["']?[ \t]*[:=][ \t]*)?${VALUE}`;
const COMMA = String.raw`[ \t]*,[ \t]*(?:(?:and|or|&)[ \t]+)?`;
const CONJUNCTION = String.raw`[ \t]+(?:and|or)[ \t]+|[ \t]*&[ \t]*`;
const API_KEY = String.raw`\b[A-Za-z0-9_]*api[ \t_-]*key`;
const API_KEYS = [
  String.raw`(${API_KEY}s?\\*["']\s*[:=]\s*)${VALUE}`,
  String.raw`(${API_KEY}\s*[:=]\s*)${ITEM}(?:${COMMA}${ITEM})*`,
  String.raw`(${API_KEY}s\s*[:=]\s*)${ITEM}(?:(?:${COMMA}|${CONJUNCTION})${ITEM})*`,
].map((pattern) => new RegExp(pattern, "gi"));
// QDash's own tools are named `qdash_...` too, in lower case without digits, so a QDash key must
// hold a digit or an upper-case letter.
const BARE_TOKEN = new RegExp(
  [
    String.raw`\b(?:qdash_(?=[A-Za-z0-9_-]*[A-Z0-9])[A-Za-z0-9_-]{16,}`,
    String.raw`gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}`,
    String.raw`xox[a-z]-[A-Za-z0-9-]{10,}`,
    String.raw`(?:AKIA|ASIA)[A-Z0-9]{16}`,
    String.raw`eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*)`,
  ].join("|"),
  "g",
);

/** `text` with the credentials written inside it, and each of `secrets`, replaced by `[redacted]`. */
export function redactFeedbackText(text: string, secrets: Iterable<string> = []): string {
  let out = redactCredentialText(scrubSecrets(text.replace(PEM_BLOCK, REDACTED), secrets));
  for (const pattern of API_KEYS) out = out.replace(pattern, (_match, prefix: string) => `${prefix}${REDACTED}`);
  return out.replace(BARE_TOKEN, REDACTED);
}
