/**
 * The one project a tool call works in. Without a project of its own, each QDash request goes to the
 * user's default project at that moment, which may change between two requests of a call. So the
 * default is settled once, before the tool runs, and every request of the call, those of a Code Mode
 * script included, names it, as does the usage report of the call (usage.ts).
 */
import type { AuthInfo } from "@modelcontextprotocol/sdk/server/auth/types.js";
import type { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";

/** How long a call waits to learn the default project before it runs without one settled. */
const LOOKUP_TIMEOUT_MS = 2_000;
const DEFAULT_PROJECT = "defaultProjectId";

export interface Invocation {
  /** The connection of the call, which names `projectId` if that is known. */
  connect(): Promise<QDashConnection>;
  /** Undefined when the user has no default project, or QDash did not tell it. */
  readonly projectId: string | undefined;
}

/** What an HTTP request's check learned, for the calls the request carries. */
export function verifiedAuth(token: string, defaultProjectId: string | undefined): AuthInfo {
  return {
    token,
    clientId: "",
    scopes: [],
    extra: { [DEFAULT_PROJECT]: defaultProjectId ?? null },
  };
}

/**
 * The user's default project: as `auth` has it, whose request asked QDash a moment ago, else as QDash
 * answers now.
 */
async function defaultProject(
  connection: QDashConnection,
  auth: AuthInfo | undefined,
  signal: AbortSignal,
): Promise<string | undefined> {
  const verified = auth?.extra?.[DEFAULT_PROJECT];
  if (verified === null || typeof verified === "string") return verified || undefined;
  const user = await connection.qdash.send(
    (options) => connection.api.auth.getCurrentUser(options),
    { signal },
  );
  return user.default_project_id || undefined;
}

/**
 * Settle the project of a call that connects with `connect`. It never fails the call, and takes at
 * most `LOOKUP_TIMEOUT_MS`, the sign-in of a profile with a password included.
 */
export async function pinInvocation(
  connect: (signal?: AbortSignal) => Promise<QDashConnection>,
  { auth, signal }: { auth?: AuthInfo | undefined; signal: AbortSignal },
): Promise<Invocation> {
  // Aborted by the deadline only: after a lookup in time, the call goes on with its session.
  const lookup = new AbortController();
  const settle = async (): Promise<Invocation> => {
    const connection = await connect(lookup.signal);
    const own = connection.config.projectId;
    if (own) return { connect: async () => connection, projectId: own };
    const stop = AbortSignal.any([lookup.signal, signal]);
    // A refused lookup leaves the session as good as it was.
    const projectId = await defaultProject(connection, auth, stop).catch(() => undefined);
    const settled = projectId === undefined ? connection : connection.withProject(projectId);
    return { connect: async () => settled, projectId };
  };
  let deadline: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      settle(),
      new Promise<never>((_resolve, reject) => {
        deadline = setTimeout(() => {
          const late = new Error("QDash did not tell the default project in time");
          lookup.abort(late);
          reject(late);
        }, LOOKUP_TIMEOUT_MS);
      }),
    ]);
  } catch {
    // A session of its own, which the end of the lookup does not cancel.
    return { connect: () => connect(), projectId: undefined };
  } finally {
    clearTimeout(deadline);
  }
}
