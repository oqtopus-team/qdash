/**
 * The QDash connection of one remote MCP request: the server's configured API base URL, and
 * the caller's token and project. It is built from those values alone; no environment
 * variable, profile, or config file is read, also not for a proxy or a password.
 */
import { QDash, QDashConfig } from "@oqtopus-team/qdash-sdk";
import { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";
import { sdkStatusCode } from "@oqtopus-team/pi-qdash/extensions/lib/connection/errors.ts";

import type { AuthFailure, RemoteCaller } from "./auth.ts";

/** Where the server reaches QDash: its own configuration, never the caller's. */
export interface QDashUpstream {
  /** The QDash API base URL, such as `http://api:5715`. */
  readonly baseUrl: string;
  /** The fetch requests go through (tests, or a custom transport); default the global fetch. */
  readonly fetch?: typeof fetch;
}

/** `base` whose every request, a sign-in included, `signal` cancels as well. */
export function cancellableFetch(base: typeof fetch, signal: AbortSignal): typeof fetch {
  return (input, init) =>
    base(input, {
      ...init,
      signal: init?.signal ? AbortSignal.any([init.signal, signal]) : signal,
    });
}

/**
 * `base` sending the token `token()` returns as each request leaves, in place of the one its
 * connection was built with. A connection may outlive its token: a call keeps one while its user
 * answers an approval, or while it waits for a run.
 */
export function currentTokenFetch(base: typeof fetch, token: () => string): typeof fetch {
  return (input, init) => {
    const headers = new Headers(
      init?.headers ?? (input instanceof Request ? input.headers : undefined),
    );
    if (headers.has("authorization")) headers.set("authorization", `Bearer ${token()}`);
    return base(input, { ...init, headers });
  };
}

/** A connection factory acting as `caller`, for `runInQDashConnectionScope`. */
export function callerConnection(
  upstream: QDashUpstream,
  caller: RemoteCaller,
): () => Promise<QDashConnection> {
  const config = new QDashConfig({
    baseUrl: upstream.baseUrl,
    apiToken: caller.token,
    ...(caller.projectId ? { projectId: caller.projectId } : {}),
  });
  // An empty environment: the SDK must not pick up a password variable or proxy setting.
  const options = { env: {}, ...(upstream.fetch ? { fetch: upstream.fetch } : {}) };
  return async () => new QDashConnection(new QDash(config, options));
}

export type VerifyResult =
  /** `defaultProjectId` is the user's own, whatever project the request names. */
  | { ok: true; userId?: string; defaultProjectId?: string }
  | { ok: false; failure: AuthFailure }
  | { ok: false; unavailable: true };

/**
 * Whether QDash accepts the caller. `GET /auth/me` checks the token only; it ignores
 * `X-Project-Id`. So for a named project, `GET /projects/{project_id}` checks that the user
 * may read it, with the same permission check as every project-scoped read. A 401 is an
 * invalid token, a 403 a user or project QDash refuses, a 404 a project QDash does not have;
 * any other failure means QDash could not answer, and says nothing about the caller.
 */
export async function verifyCaller(
  connect: () => Promise<QDashConnection>,
  projectId?: string,
): Promise<VerifyResult> {
  try {
    const connection = await connect();
    const { user_id: userId, default_project_id: defaultProjectId } =
      await connection.getCurrentUser();
    if (projectId !== undefined) {
      await connection.qdash.read((options) =>
        connection.api.projects.getProject({ project_id: projectId }, options),
      );
    }
    return {
      ok: true,
      ...(userId ? { userId } : {}),
      ...(defaultProjectId ? { defaultProjectId } : {}),
    };
  } catch (error) {
    const status = sdkStatusCode(error);
    if (status === 401) {
      return {
        ok: false,
        failure: {
          status: 401,
          error: "invalid_token",
          description: "QDash did not accept the bearer token.",
        },
      };
    }
    if (status === 404 && projectId !== undefined) {
      return {
        ok: false,
        failure: {
          status: 404,
          error: "invalid_request",
          description: "QDash has no project with the X-Project-Id ID.",
        },
      };
    }
    if (status === 403) {
      return {
        ok: false,
        failure: {
          status: 403,
          error: "insufficient_scope",
          description: "QDash refused the user or the X-Project-Id project.",
        },
      };
    }
    return { ok: false, unavailable: true };
  }
}
