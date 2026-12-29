/**
 * Streamable HTTP sessions of the remote endpoint with writes enabled. A session exists so the
 * server can ask its user (elicitation) and report progress while a call runs; it is bound to
 * the project and a digest of the bearer token or verified Access account. Comparing the
 * digest takes constant time. A request naming a session it does not own is answered as if
 * the session did not exist, so no caller can use, probe, or end another caller's session.
 *
 * The store holds a bounded number of sessions and closes one left idle (no request open and
 * none for `idleTtlMs`); `closeAll` ends every session for a shutdown.
 */
import { createHash, timingSafeEqual } from "node:crypto";

import type { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import type { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";

import type { RemoteCaller, SessionCredential } from "./auth.ts";

export const DEFAULT_MAX_SESSIONS = 64;
export const DEFAULT_SESSION_IDLE_TTL_MS = 30 * 60 * 1000;

/** One session: its transport and server, and the caller it belongs to. */
export interface McpSession {
  readonly id: string;
  readonly transport: StreamableHTTPServerTransport;
  readonly mcp: McpServer;
  readonly tokenDigest: Buffer;
  readonly projectId: string | undefined;
  /** Only for a delegated session, whose owner's token changes while it is open. */
  readonly credential: SessionCredential | undefined;
  /** Requests of the session being answered; an idle session has none. */
  open: number;
  lastSeen: number;
}

export interface SessionStoreOptions {
  readonly maxSessions?: number;
  readonly idleTtlMs?: number;
  readonly now?: () => number;
}

/** The session store keeps a digest of the verified owner, never a raw credential. */
export function tokenDigest(token: string): Buffer {
  return createHash("sha256").update(token, "utf8").digest();
}

function ownerDigest(caller: RemoteCaller): Buffer {
  return tokenDigest(
    caller.accessUserId ? "access:" + caller.accessUserId : "bearer:" + caller.token,
  );
}

export class McpSessionStore {
  readonly maxSessions: number;
  readonly idleTtlMs: number;
  readonly #now: () => number;
  readonly #sessions = new Map<string, McpSession>();
  // Sessions being created: counted against the limit until they initialize or fail.
  #reserved = 0;

  constructor(options: SessionStoreOptions = {}) {
    this.maxSessions = options.maxSessions ?? DEFAULT_MAX_SESSIONS;
    this.idleTtlMs = options.idleTtlMs ?? DEFAULT_SESSION_IDLE_TTL_MS;
    this.#now = options.now ?? Date.now;
  }

  get size(): number {
    return this.#sessions.size;
  }

  /** Reserve room for a new session; false when the store is full even after a sweep. */
  reserve(): boolean {
    if (this.#sessions.size + this.#reserved >= this.maxSessions) this.sweep();
    if (this.#sessions.size + this.#reserved >= this.maxSessions) return false;
    this.#reserved += 1;
    return true;
  }

  /** Give back a reservation: the session was added, or its creation failed. */
  release(): void {
    if (this.#reserved > 0) this.#reserved -= 1;
  }

  add(
    id: string,
    transport: StreamableHTTPServerTransport,
    mcp: McpServer,
    caller: RemoteCaller,
    credential?: SessionCredential,
  ): McpSession {
    const session: McpSession = {
      id,
      transport,
      mcp,
      tokenDigest: ownerDigest(caller),
      projectId: caller.projectId,
      credential,
      open: 0,
      lastSeen: this.#now(),
    };
    this.#sessions.set(id, session);
    return session;
  }

  /** The session `id` when `caller` owns it; undefined when it is unknown or another's. */
  owned(id: string, caller: RemoteCaller): McpSession | undefined {
    const session = this.#sessions.get(id);
    if (!session) return undefined;
    const sameToken = timingSafeEqual(session.tokenDigest, ownerDigest(caller));
    return sameToken && session.projectId === caller.projectId ? session : undefined;
  }

  /**
   * Note a request of `session`, and when `holds` count it as open (so the session is not idle)
   * until the returned function is called.
   */
  begin(session: McpSession, holds = true): () => void {
    session.lastSeen = this.#now();
    if (!holds) return () => undefined;
    session.open += 1;
    let ended = false;
    return () => {
      if (ended) return;
      ended = true;
      session.open -= 1;
      session.lastSeen = this.#now();
    };
  }

  /** Forget `id`; its transport closed. */
  remove(id: string | undefined): void {
    if (id !== undefined) this.#sessions.delete(id);
  }

  /** Close every session idle for longer than the TTL. */
  sweep(): void {
    const now = this.#now();
    for (const session of [...this.#sessions.values()]) {
      if (session.open === 0 && now - session.lastSeen > this.idleTtlMs) this.#close(session);
    }
  }

  /** Close every session, for a shutdown. */
  async closeAll(): Promise<void> {
    await Promise.all([...this.#sessions.values()].map((session) => this.#close(session)));
  }

  async #close(session: McpSession): Promise<void> {
    this.#sessions.delete(session.id);
    await session.transport.close().catch(() => undefined);
    await session.mcp.close().catch(() => undefined);
  }
}
