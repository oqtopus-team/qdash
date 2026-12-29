/**
 * Who a remote MCP request acts as: the QDash bearer token of its `Authorization` header and
 * the optional `X-Project-Id`. Nothing else names the caller: no config file, profile, or
 * `QDASH_*` variable of the server is read.
 */
import type { IncomingHttpHeaders } from "node:http";

import { scrubSecrets } from "@oqtopus-team/pi-qdash/extensions/lib/connection/connection-secrets.ts";

export { scrubSecrets };

/** The QDash identity of one request. Never logged, and never put in a response. */
export interface RemoteCaller {
  readonly token: string;
  /** Only set after the API verifies a delegated assertion and resolves the linked account. */
  readonly accessUserId?: string;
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

/** How many of a session's latest tokens are scrubbed from its results. */
const SCRUBBED_TOKENS = 8;

/**
 * The credential of a delegated session. Cloudflare signs a new assertion for the same user as the
 * old one expires, so the session acts with the one its latest request brought, also in a call
 * that an earlier request started.
 */
export class SessionCredential {
  /** Latest first; a text may still quote an earlier one. */
  #tokens: readonly string[];

  constructor(caller: RemoteCaller) {
    this.#tokens = [caller.token];
  }

  get token(): string {
    return this.#tokens[0] ?? "";
  }

  /** Act with the token of `caller`, whom QDash verified as the owner of the session. */
  renew(caller: RemoteCaller): void {
    const earlier = this.#tokens.filter((token) => token !== caller.token);
    this.#tokens = [caller.token, ...earlier].slice(0, SCRUBBED_TOKENS);
  }

  /** `text` without any of the session's latest tokens. */
  scrub(text: string): string {
    return scrubSecrets(text, this.#tokens);
  }
}

/** Replace every occurrence of the caller's token in `text`, for messages a response carries. */
export function withoutSecret(text: string, caller: RemoteCaller): string {
  return scrubSecrets(text, [caller.token]);
}
