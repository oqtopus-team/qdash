/**
 * The three texts telemetry records about a call: the client's name, the server's version, and the
 * tool's name. Each is kept whole or not at all: replacing the credential in a text would keep what
 * was around it, such as a person's name or a path.
 *
 * QDash applies the same rules before it stores a usage report
 * (`src/qdash/api/services/mcp_usage.py`); the shared cases in
 * `test/fixtures/usage-metadata-cases.json` keep the two in step.
 */
import { redactFeedbackText } from "@oqtopus-team/pi-qdash/extensions/lib/forum/feedback-redaction.ts";

import { isVersion, QDASH_MCP_VERSION } from "./version.ts";

/** How a call of a tool the server does not offer is recorded, whatever its name was. */
export const REFUSED_TOOL = "(refused)";
/** How a version that is none is recorded. */
export const UNKNOWN_VERSION = "unknown";

// One product token such as `claude-code`, then perhaps a version. Words separated by spaces could
// be anything, a person's name included, so only the names of known clients may have them.
const PRODUCT =
  /Visual Studio Code(?: - Insiders)?|(?=.{1,40}(?:[ /]|$))[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)*/;
// `2.1`, `v1.108.0`, or `1.2.0-beta.3`.
const CLIENT_VERSION =
  /v?(?<numbers>\d{1,6}(?:\.\d{1,6}){0,2})(?<suffix>[-+][A-Za-z][A-Za-z0-9]{0,15}(?:[.-][A-Za-z0-9]{1,16}){0,3})?/;
const CLIENT_NAME = new RegExp(`^(?<product>${PRODUCT.source})(?:[ /]${CLIENT_VERSION.source})?$`);
// Words of at most 16 characters, so a long random string is no tool's name.
const TOOL_NAME = /^(?=.{1,64}$)qdash_[a-z][a-z0-9]{0,15}(?:_[a-z0-9]{1,16})*$/;

// Digits as in a phone or an identity number, also with separators between them. A name has a
// digit or two, and the numbers of a version have eight at most, as in 2026.12.31.
const FIVE_DIGITS = /(?:[0-9][^0-9]*){5}/;
const NINE_DIGITS = /(?:[0-9][^0-9]*){9}/;
// In a server's version: nine digits in a row, more than a date has, nine in its own three numbers,
// or groups of digits after them.
const VERSION_NUMBER = new RegExp(
  [/[0-9]{9}/, /^v?(?:[0-9]\.?){8,}[0-9]/, /[-+].*[0-9]{2,}[-._][0-9]{2,}[-._][0-9]{2,}/]
    .map(({ source }) => source)
    .join("|"),
);

const CREDENTIAL_WORD =
  /token|passw(?:or)?d|secret|credential|authorization|bearer|cookie|(?:api|access|private)[_-]?key/i;
const QDASH_KEY = /qdash_[A-Za-z0-9_-]{16,}/i;
// A run of letters and digits long enough to be a key, or a UUID.
const OPAQUE =
  /[A-Za-z0-9]{20,}|(?=[A-Za-z]*[0-9])(?=[0-9]*[A-Za-z])[A-Za-z0-9]{16,}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/i;

type Scrub = (text: string) => string;

/** Whether `text` holds, names, or looks like a credential. */
const holdsCredential = (text: string, scrub: Scrub = (value) => value) =>
  CREDENTIAL_WORD.test(text) ||
  OPAQUE.test(text) ||
  scrub(text) !== text ||
  redactFeedbackText(text) !== text;

/** The name a client gave itself, if it is a product's name and perhaps its version. */
export function safeClientName(name: string | undefined, scrub: Scrub): string | undefined {
  const text = name?.trim() ?? "";
  const { product, numbers = "", suffix = "" } = CLIENT_NAME.exec(text)?.groups ?? {};
  const refused =
    product === undefined ||
    FIVE_DIGITS.test(product) ||
    NINE_DIGITS.test(numbers) ||
    FIVE_DIGITS.test(suffix) ||
    QDASH_KEY.test(text) ||
    holdsCredential(text, scrub);
  return refused ? undefined : text;
}

/** `version`, or `UNKNOWN_VERSION` when it is none. */
export function safeVersion(version: string): string {
  return isVersion(version) && !VERSION_NUMBER.test(version) && !holdsCredential(version)
    ? version
    : UNKNOWN_VERSION;
}

/** The version this server names itself in what it logs and sends. */
export const REPORTED_VERSION = safeVersion(QDASH_MCP_VERSION);

/** `name`, or `REFUSED_TOOL` when it cannot be a tool's name. */
export function safeToolName(name: string): string {
  return TOOL_NAME.test(name) && !FIVE_DIGITS.test(name) && !holdsCredential(name)
    ? name
    : REFUSED_TOOL;
}
