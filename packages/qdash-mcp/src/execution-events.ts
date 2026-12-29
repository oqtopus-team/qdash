import { createHash, createCipheriv, createDecipheriv, randomBytes } from "node:crypto";
import {
  mkdirSync,
  readFileSync,
  renameSync,
  writeFileSync,
  existsSync,
  readdirSync,
  unlinkSync,
  lstatSync,
} from "node:fs";
import { join } from "node:path";
import type { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { McpError } from "@modelcontextprotocol/sdk/types.js";
import { z } from "zod";
import type { RemoteCaller } from "./auth.ts";
import { callerConnection, verifyCaller, type QDashUpstream } from "./connection.ts";
import {
  callbackUrl,
  challenge,
  postWebhook,
  signedPost,
  type Destination,
  type Post,
} from "./event-webhook.ts";

const names = z.enum([
  "execution.started",
  "execution.completed",
  "execution.failed",
  "execution.cancelled",
]);
const text = z.string().min(1).max(512);
const filters = z.strictObject({ chip_id: text.optional(), flow_name: text.optional() });
const delivery = z.object({ mode: z.literal("webhook"), url: z.string().max(4096) });
const identity = z.object({ name: names, arguments: filters.default({}), delivery });
const subscribe = identity.extend({
  delivery: delivery.extend({
    secret: z
      .string()
      .regex(/^whsec_[A-Za-z0-9+/]{32,86}={0,2}$/)
      .refine((s) => {
        const bytes = Buffer.from(s.slice(6), "base64");
        return bytes.length >= 24 && bytes.length <= 64 && bytes.toString("base64") === s.slice(6);
      }),
  }),
  ttlMs: z.number().int().positive().nullish(),
  cursor: z.null().optional(),
});
const transition = z.object({
  name: names,
  project_id: text,
  execution_id: text,
  timestamp: z.iso.datetime({ offset: true }),
});
type Transition = z.infer<typeof transition>;
const properties = { chip_id: { type: "string" }, flow_name: { type: "string" } };
const events = names.options.map((name) => ({
  name,
  description:
    "A QDash execution " +
    name.split(".")[1] +
    " in the connected project. Read details with qdash_get_execution.",
  delivery: ["webhook"],
  inputSchema: { type: "object", properties, additionalProperties: false },
  payloadSchema: {
    type: "object",
    properties: { ...properties, execution_id: { type: "string" }, project_id: { type: "string" } },
    required: ["execution_id", "project_id", "chip_id", "flow_name"],
    additionalProperties: false,
  },
}));
interface Subscription extends Destination {
  user: string;
  project: string;
  token: string;
  name: Transition["name"];
  filters: z.infer<typeof filters>;
  since: number;
  expires: number;
}
interface Job {
  sub: string;
  event: Transition;
  attempt: number;
  next: number;
}
interface State {
  subscriptions: Record<string, Subscription>;
  jobs: Record<string, Job>;
}
export interface EventConfig {
  inbox: string;
  stateFile: string;
  key: Buffer;
  host?: string;
  post?: Post;
}
const hash = (fields: unknown[]) =>
  createHash("sha256").update(JSON.stringify(fields)).digest("hex");
const invalid = () => new McpError(-32602, "Invalid event parameters");
const unavailable = () => new McpError(-32603, "Event service unavailable");

// A single runtime owns this encrypted snapshot. The worker can only see the inbox.
export class ExecutionEvents {
  private state: State = { subscriptions: {}, jobs: {} };
  private readonly verified = new Map<string, number>();
  private timer?: ReturnType<typeof setInterval>;
  private pending?: Promise<void>;
  private readonly post: Post;
  constructor(
    private config: EventConfig,
    private upstream: QDashUpstream,
  ) {
    this.post = config.post ?? postWebhook;
    const { stateFile, key, inbox, host } = config;
    if (host !== undefined) callbackUrl("https://" + host + "/", host);
    if (key.length !== 32) throw new Error("Expected a 32-byte event key");
    mkdirSync(inbox, { recursive: true });
    if (existsSync(stateFile)) {
      const sealed = readFileSync(stateFile);
      const decipher = createDecipheriv("aes-256-gcm", key, sealed.subarray(0, 12));
      decipher.setAuthTag(sealed.subarray(12, 28));
      decipher.setAAD(Buffer.from(upstream.baseUrl));
      this.state = JSON.parse(
        Buffer.concat([decipher.update(sealed.subarray(28)), decipher.final()]).toString(),
      );
    }
  }
  private save(state: State) {
    const { stateFile, key } = this.config;
    const iv = randomBytes(12);
    const cipher = createCipheriv("aes-256-gcm", key, iv);
    cipher.setAAD(Buffer.from(this.upstream.baseUrl));
    const encrypted = Buffer.concat([cipher.update(JSON.stringify(state)), cipher.final()]);
    const tmp = stateFile + "." + randomBytes(8).toString("hex");
    writeFileSync(tmp, Buffer.concat([iv, cipher.getAuthTag(), encrypted]), {
      mode: 0o600,
      flag: "wx",
    });
    renameSync(tmp, stateFile);
    this.state = state;
  }
  start() {
    this.timer = setInterval(() => {
      void this.flush().catch(() => console.warn("[qdash-mcp] event queue unavailable"));
    }, 1000);
    this.timer.unref();
  }
  async close() {
    clearInterval(this.timer);
    await this.pending;
  }
  register(mcp: McpServer, caller: RemoteCaller) {
    // Validate inside the handler so schema diagnostics never echo delivery secrets.
    mcp.server.setRequestHandler(
      z.object({ method: z.literal("events/list"), params: z.unknown().optional() }),
      ({ params }) => {
        if (!z.object({ cursor: z.null().optional() }).optional().safeParse(params).success)
          throw invalid();
        return { resultType: "complete", events };
      },
    );
    for (const method of ["events/subscribe", "events/unsubscribe"] as const) {
      mcp.server.setRequestHandler(
        z.object({ method: z.literal(method), params: z.unknown() }),
        async ({ params }, { authInfo }) => {
          try {
            if (!authInfo?.token) throw unavailable();
            return await this.change(
              { ...caller, token: authInfo.token },
              params,
              method === "events/unsubscribe",
            );
          } catch (error) {
            if (error instanceof McpError) throw error;
            throw unavailable();
          }
        },
      );
    }
  }
  private remove(id: string) {
    const state = structuredClone(this.state);
    delete state.subscriptions[id];
    for (const [key, job] of Object.entries(state.jobs)) if (job.sub === id) delete state.jobs[key];
    this.save(state);
  }
  private async change(caller: RemoteCaller, params: unknown, stop: boolean) {
    const parsed = identity.safeParse(params);
    if (!parsed.success) throw invalid();
    const {
      name,
      arguments: args,
      delivery: { url },
    } = parsed.data;
    try {
      callbackUrl(url, this.config.host);
    } catch {
      throw invalid();
    }
    const verified = await verifyCaller(callerConnection(this.upstream, caller), caller.projectId);
    if (!verified.ok || !verified.userId) throw unavailable();
    const project = caller.projectId ?? verified.defaultProjectId;
    if (!project) throw invalid();
    const user = verified.userId;
    const id = hash([
      user,
      project,
      Boolean(caller.accessUserId),
      url,
      name,
      args.chip_id,
      args.flow_name,
    ]);
    if (stop) {
      if (this.state.subscriptions[id]) this.remove(id);
      return { resultType: "complete" };
    }
    const request = subscribe.safeParse(params);
    if (!request.success) throw invalid();
    const secret = request.data.delivery.secret;
    const old = this.state.subscriptions[id];
    const now = Date.now();
    const active = old && old.expires > now;
    if (
      !old &&
      (Object.keys(this.state.subscriptions).length >= 512 ||
        Object.values(this.state.subscriptions).filter((s) => s.user === user).length >= 64)
    )
      throw new McpError(-32000, "Event subscription limit reached");
    let expires = now + Math.min(request.data.ttlMs ?? 86400000, 86400000);
    if (caller.accessUserId) {
      // Only shorten the grant. The upstream verified this request's signed assertion.
      const exp = JSON.parse(Buffer.from(caller.token.split(".")[2], "base64url").toString()).exp;
      if (!Number.isSafeInteger(exp) || exp * 1000 <= now) throw unavailable();
      expires = Math.min(expires, exp * 1000);
    }
    const sub: Subscription = {
      id,
      user,
      project,
      name,
      url,
      secret,
      token: caller.token,
      filters: args,
      since: active ? old.since : now,
      expires,
    };
    if (active && old.secret !== secret) sub.previous = { secret: old.secret, until: now + 60000 };
    else if (active && old.previous && old.previous.until > now) sub.previous = old.previous;
    const endpoint = hash([user, project, url]);
    for (const [key, until] of this.verified) if (until <= now) this.verified.delete(key);
    if (!this.verified.has(endpoint)) {
      if (!(await challenge(this.post, this.config.host, sub).catch(() => false))) {
        throw new McpError(-32015, "Callback verification failed", { reason: "challenge_failed" });
      }
      this.verified.set(endpoint, now + 300000);
    }
    if (
      this.state.subscriptions[id] !== old &&
      JSON.stringify(this.state.subscriptions[id]) !== JSON.stringify(old)
    )
      throw unavailable();
    if (sub.expires <= Date.now()) throw invalid();
    const state = structuredClone(this.state);
    state.subscriptions[id] = sub;
    this.save(state);
    return {
      id,
      resultType: "complete",
      refreshBefore: new Date(sub.expires).toISOString(),
      cursor: null,
      truncated: false,
    };
  }
  flush(now = Date.now()) {
    this.pending ??= this.processInbox(now).finally(() => {
      this.pending = undefined;
    });
    return this.pending;
  }
  private async processInbox(now: number) {
    for (const sub of Object.values(this.state.subscriptions))
      if (sub.expires <= Date.now()) this.remove(sub.id);
    const { inbox } = this.config;
    for (const file of readdirSync(inbox)
      .filter((f) => /^[a-f0-9]{32}\.json$/.test(f))
      .slice(0, 100)) {
      // Backpressure stays in the spool while callbacks are unavailable.
      if (Object.keys(this.state.jobs).length >= 1024) break;
      const path = join(inbox, file);
      const stat = lstatSync(path);
      if (!stat.isFile()) continue;
      if (stat.size > 8192) {
        renameSync(path, path + ".invalid");
        continue;
      }
      let event: Transition;
      try {
        event = transition.parse(JSON.parse(readFileSync(path, "utf8")));
      } catch {
        renameSync(path, path + ".invalid");
        console.warn("[qdash-mcp] invalid execution event");
        continue;
      }
      const state = structuredClone(this.state);
      let changed = false;
      for (const sub of Object.values(state.subscriptions)) {
        if (
          sub.project !== event.project_id ||
          sub.name !== event.name ||
          Date.parse(event.timestamp) < sub.since
        )
          continue;
        const id = hash([sub.id, event.execution_id, event.name, event.timestamp]);
        state.jobs[id] ??= { sub: sub.id, event, attempt: 0, next: 0 };
        changed = true;
      }
      if (changed) this.save(state);
      unlinkSync(path);
    }
    for (const [id, job] of Object.entries(this.state.jobs)) {
      if (job.next > now) continue;
      const sub = this.state.subscriptions[job.sub];
      if (!sub || sub.expires <= Date.now()) continue;
      const outcome = await this.send(sub, job.event, id).catch(() => "retry");
      if (!this.current(sub)) continue;
      if (outcome === "stop") {
        this.remove(sub.id);
        continue;
      }
      const state = structuredClone(this.state);
      if (outcome === "retry" && job.attempt < 5)
        state.jobs[id] = {
          ...job,
          attempt: job.attempt + 1,
          next: Date.now() + 2000 * 2 ** job.attempt,
        };
      else delete state.jobs[id];
      this.save(state);
    }
  }
  private current(sub: Subscription) {
    const value = this.state.subscriptions[sub.id];
    return (
      value?.expires > Date.now() &&
      value.secret === sub.secret &&
      value.token === sub.token &&
      value.since === sub.since
    );
  }
  private async send(sub: Subscription, event: Transition, id: string) {
    const connect = callerConnection(this.upstream, { token: sub.token, projectId: sub.project });
    const auth = await verifyCaller(connect, sub.project);
    if (!auth.ok) return "failure" in auth ? "stop" : "retry";
    if (auth.userId !== sub.user) return "stop";
    const connection = await connect();
    const detail = await connection.getExecution(event.execution_id, AbortSignal.timeout(10000));
    const chip_id = detail.chip_id ?? "";
    const flow_name = detail.flow_name ?? "";
    if (
      (sub.filters.chip_id && sub.filters.chip_id !== chip_id) ||
      (sub.filters.flow_name && sub.filters.flow_name !== flow_name)
    )
      return "skip";
    if (!this.current(sub) || Date.parse(event.timestamp) < sub.since) return "skip";
    const { status } = await signedPost(this.post, this.config.host, sub, id, {
      eventId: id,
      name: sub.name,
      timestamp: event.timestamp,
      cursor: null,
      data: { execution_id: event.execution_id, project_id: sub.project, chip_id, flow_name },
    });
    if (status === 410) return "stop";
    if (status === 408 || status === 429 || status >= 500) return "retry";
    return "done";
  }
}
