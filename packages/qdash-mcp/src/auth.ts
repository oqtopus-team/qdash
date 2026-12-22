/**
 * Who a remote MCP request acts as: the QDash bearer token of its `Authorization` header and
 * the optional `X-Project-Id`. Nothing else names the caller: no config file, profile, or
 * `QDASH_*` variable of the server is read.
 */
import type { IncomingHttpHeaders } from "node:http";

/** The QDash identity of one request. Never logged, and never put in a response. */
export interface RemoteCaller {
  readonly token: string;
  readonly projectId?: string;
}

/** Why a request is refused before any MCP message is read. */
export interface AuthFailure {
  readonly status: 400 | 401 | 403 | 404;
  /** RFC 6750 error code, also sent in `WWW-Authenticate` for 401 and 403. */
  readonly error: "invalid_request" | "invalid_token" | "insufficient_scope";
  readonly description: string;
}

export type CallerResult = { ok: true; caller: RemoteCaller } | { ok: false; failure: AuthFailure };

// RFC 6750 b64token; the scheme name is case-insensitive.
const BEARER = /^Bearer +([A-Za-z0-9\-._~+/]+=*) *$/i;
// QDash project IDs are opaque identifiers; anything else is refused rather than forwarded.
const PROJECT_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;

/** The caller a request names, or why it names none. */
export function callerFromHeaders(headers: IncomingHttpHeaders): CallerResult {
  const authorization = headers.authorization;
  if (typeof authorization !== "string" || authorization.trim() === "") {
    return {
      ok: false,
      failure: {
        status: 401,
        error: "invalid_request",
        description: "A QDash bearer token is required.",
      },
    };
  }
  const match = BEARER.exec(authorization);
  if (!match?.[1]) {
    return {
      ok: false,
      failure: {
        status: 401,
        error: "invalid_token",
        description: "The Authorization header must be 'Bearer <QDash access token>'.",
      },
    };
  }
  const project = headers["x-project-id"];
  if (project === undefined) return { ok: true, caller: { token: match[1] } };
  if (typeof project !== "string" || !PROJECT_ID.test(project)) {
    return {
      ok: false,
      failure: {
        status: 400,
        error: "invalid_request",
        description: "X-Project-Id must be one project ID.",
      },
    };
  }
  return { ok: true, caller: { token: match[1], projectId: project } };
}

/** The `WWW-Authenticate` value of a refused request (RFC 6750 section 3). */
export function wwwAuthenticate(failure: AuthFailure): string {
  // A request without credentials gets no error code (RFC 6750 section 3.1).
  if (failure.status === 401 && failure.error === "invalid_request")
    return 'Bearer realm="qdash-mcp"';
  return `Bearer realm="qdash-mcp", error="${failure.error}", error_description="${failure.description}"`;
}

const REDACTED = "[redacted]";

/**
 * Every form a secret may take in output: as is, and as it appears inside a JSON string (a
 * secret holding `"`, `\\`, or a control character is escaped there).
 */
function secretForms(secret: string): string[] {
  return [secret, JSON.stringify(secret).slice(1, -1)];
}

function regexLiteral(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Replace every occurrence of each secret in `text`, raw or JSON-escaped, with `[redacted]`.
 * One pass over `text`, longest form first: a secret inside another is replaced as part of
 * the longer one, and a secret that is part of `[redacted]` cannot rewrite an earlier marker.
 * Empty secrets are skipped.
 */
export function scrubSecrets(text: string, secrets: Iterable<string>): string {
  const forms = [
    ...new Set([...secrets].filter((secret) => secret.length > 0).flatMap(secretForms)),
  ].sort((a, b) => b.length - a.length);
  if (forms.length === 0) return text;
  return text.replace(new RegExp(forms.map(regexLiteral).join("|"), "g"), REDACTED);
}

/** Replace every occurrence of the caller's token in `text`, for messages a response carries. */
export function withoutSecret(text: string, caller: RemoteCaller): string {
  return scrubSecrets(text, [caller.token]);
}
