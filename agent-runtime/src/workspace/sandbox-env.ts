/**
 * The Agent workspace: a conversation's directory and shell in the
 * agent-sandbox container, offered to the model as pi-durable's `read`,
 * `write`, `edit` and `bash` tools.
 *
 * The runtime itself never runs model-written code. Each open conversation
 * holds one pi-env `Connection`, whose daemon the agent-sandbox server starts
 * for the conversation's owner (sandbox/server.ts) through the Unix socket relay
 * (sandbox-relay.ts); pi-env's `RemoteExecutionEnv` then performs every file
 * operation and command there. Nothing is configured when AGENT_SANDBOX_SOCKET
 * is unset: the tools are not offered and the runtime works as before.
 */
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";
import type { ExecutionEnv } from "@earendil-works/pi-durable/env";
import { Connection, RemoteExecutionEnv } from "@earendil-works/pi-env";

import { DEFAULT_SANDBOX_SOCKET, workspaceName } from "../../sandbox/protocol.ts";
import { runtimeAssets } from "../config/runtime-assets.ts";

/** The pi-durable coding tools the workspace enables, as the model sees them. */
export const WORKSPACE_TOOL_NAMES = ["bash", "edit", "read", "write"] as const;

/** `FileSystem.id`: every conversation's environment sees the same container. */
export const WORKSPACE_ENV_ID = "agent-sandbox";

export interface SandboxConfig {
  socketPath: string;
  /** Where the server keeps owner directories; the same path on both sides. */
  workspaceRoot: string;
}

/**
 * The socket's default before the container was renamed to agent-sandbox. A `.env` may still
 * name it; that path is no longer mounted, so it means the current default.
 */
export const LEGACY_DEFAULT_SOCKET = "/run/agent-exec/exec.sock";

/**
 * The workspace configuration from the environment, or `undefined` when none is set.
 * AGENT_EXEC_SOCKET is the socket's name before the rename; an empty value turns the
 * workspace off.
 */
export function sandboxConfigFromEnv(
  env: NodeJS.ProcessEnv = process.env,
  warn: (message: string) => void = (message) => console.warn(`[agent-runtime] ${message}`),
): SandboxConfig | undefined {
  let socketPath = (env.AGENT_SANDBOX_SOCKET ?? env.AGENT_EXEC_SOCKET)?.trim();
  if (!socketPath) return undefined;
  if (socketPath === LEGACY_DEFAULT_SOCKET) {
    warn(
      `workspace socket ${LEGACY_DEFAULT_SOCKET} is deprecated; using ${DEFAULT_SANDBOX_SOCKET}`,
    );
    socketPath = DEFAULT_SANDBOX_SOCKET;
  }
  return { socketPath, workspaceRoot: env.AGENT_SANDBOX_WORKSPACE_ROOT?.trim() || "/workspace" };
}

/** A conversation's directory: under its owner's, named like the server names them. */
export function workspacePath(root: string, ownerId: string, sessionId: string): string {
  return join(root, workspaceName(ownerId), workspaceName(sessionId));
}

function relayCommand(): readonly string[] {
  return (
    runtimeAssets().relayCommand ?? [
      process.execPath,
      join(dirname(fileURLToPath(import.meta.url)), "sandbox-relay.ts"),
    ]
  );
}

type Log = (message: string) => void;
const defaultLog: Log = (message) => console.log(`[agent-runtime] ${message}`);

function openConnection(config: SandboxConfig, ownerId: string, log: Log): Connection {
  return new Connection({
    command: [...relayCommand(), "--socket", config.socketPath, "--owner", ownerId],
    onLog: (text) => log(`agent-sandbox: ${text.trimEnd()}`),
  });
}

/** One conversation's workspace; `close()` stops its daemon and every command it runs. */
export class SandboxWorkspace {
  readonly cwd: string;
  private readonly connection: Connection;
  private prepared: Promise<void> | undefined;

  constructor(
    private readonly config: SandboxConfig,
    ownerId: string,
    sessionId: string,
    private readonly log: Log = defaultLog,
  ) {
    this.cwd = workspacePath(config.workspaceRoot, ownerId, sessionId);
    this.connection = openConnection(config, ownerId, log);
  }

  /** The environment of one tool call; the directory is created on first use. */
  async env(cwd: string = this.cwd): Promise<ExecutionEnv> {
    this.prepared ??= this.prepare();
    try {
      await this.prepared;
    } catch (error) {
      this.prepared = undefined;
      throw error;
    }
    return this.envAt(cwd);
  }

  close(): void {
    this.connection.close();
  }

  private envAt(cwd: string): RemoteExecutionEnv {
    return new RemoteExecutionEnv({ connection: this.connection, id: WORKSPACE_ENV_ID, cwd });
  }

  private async prepare(): Promise<void> {
    const result = await this.envAt(dirname(this.cwd)).createDir(
      this.cwd,
      { recursive: true },
      BACKGROUND_CONTEXT,
    );
    if (!result.ok) throw result.error;
    this.log(`workspace ${this.cwd} ready`);
  }
}

/** Delete a conversation's directory, as its owner; nothing to do when it never existed. */
export async function removeWorkspace(
  config: SandboxConfig,
  ownerId: string,
  sessionId: string,
  log: Log = defaultLog,
): Promise<void> {
  const connection = openConnection(config, ownerId, log);
  try {
    const ownerDir = join(config.workspaceRoot, workspaceName(ownerId));
    const env = new RemoteExecutionEnv({ connection, id: WORKSPACE_ENV_ID, cwd: ownerDir });
    const result = await env.remove(
      workspacePath(config.workspaceRoot, ownerId, sessionId),
      { recursive: true, force: true },
      BACKGROUND_CONTEXT,
    );
    if (!result.ok) throw result.error;
  } finally {
    connection.close();
  }
}
