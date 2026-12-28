/**
 * Reports a server instance's tool calls to QDash (`POST /mcp-usage/events`), which counts them
 * per hour for the owners of the project they were made in. It sends the facts of telemetry.ts and
 * nothing else: no argument, result, script, credential, or error text.
 *
 * Each call belongs to the project it worked in (invocation.ts). The user may choose another default
 * project before the call is reported, so the report names the call's own; a call whose project is
 * not known is not reported.
 *
 * Reporting is advisory. A call never waits for it, a failed report is dropped without a retry or
 * a log line, and the buffer is bounded. Calls are sent together after a short interval, and the
 * rest when the instance closes, so whoever creates a reporter closes it.
 */
import type { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";
import { sdkStatusCode } from "@oqtopus-team/pi-qdash/extensions/lib/connection/errors.ts";
import type { QDashApi } from "@oqtopus-team/qdash-sdk";

import { REPORTED_VERSION } from "./metadata.ts";

/** How long a recorded call waits for others before it is sent. */
const DEFAULT_FLUSH_INTERVAL_MS = 10_000;
/** Most calls in one report; the API's limit (`McpUsageEventsCreate.events`). */
export const MAX_REPORT_EVENTS = 100;
/** Most calls kept while QDash is slow; later ones are not counted. */
export const MAX_BUFFERED_EVENTS = 500;
const REQUEST_TIMEOUT_SECONDS = 3;
/**
 * How long closing waits for the last reports, whose requests it then cancels: less than a host's
 * shutdown has left by then.
 */
const CLOSE_TIMEOUT_MS = 1_000;
// The user may not report to the project, or QDash is older than this route: it stays that way.
const PERMANENT_STATUSES: ReadonlySet<number | undefined> = new Set([403, 404, 405]);

/** Whose a call is: the project it worked in, and the client that made it, each if known. */
export interface UsageOrigin {
  readonly projectId: string | undefined;
  readonly clientName: string | undefined;
}

export interface UsageReporter {
  /** Count one finished call; one without a project is dropped. */
  record(event: QDashApi.McpUsageEvent, origin: UsageOrigin): void;
  /** Send what is left; settles within a second or so and never rejects. Later calls are dropped. */
  close(): Promise<void>;
}

interface BufferedEvent {
  readonly project: string;
  readonly client: string | undefined;
  readonly event: QDashApi.McpUsageEvent;
}

/** The events of one project and client, which make up a report. */
interface EventGroup {
  readonly project: string;
  readonly client: string | undefined;
  readonly events: QDashApi.McpUsageEvent[];
}

/** `buffered` by project and client. */
function grouped(buffered: readonly BufferedEvent[]): EventGroup[] {
  const groups = new Map<string, EventGroup>();
  for (const { project, client, event } of buffered) {
    const key = JSON.stringify([project, client]);
    const group = groups.get(key) ?? { project, client, events: [] };
    group.events.push(event);
    groups.set(key, group);
  }
  return [...groups.values()];
}

/** A reporter that sends as the caller `connect` connects; `signal` cancels its requests. */
export function createUsageReporter(options: {
  connect(signal: AbortSignal): Promise<QDashConnection>;
  flushIntervalMs?: number;
}): UsageReporter {
  // The reporter's own: cancelling a tool call must not cancel its report.
  const requests = new AbortController();
  const { signal } = requests;
  const refusedProjects = new Set<string>();
  let buffer: BufferedEvent[] = [];
  let timer: ReturnType<typeof setTimeout> | undefined;
  let sending: Promise<void> | undefined;
  let closed = false;
  let connection: Promise<QDashConnection> | undefined;

  /** One session for every report, so a profile with a password signs in once, not per call. */
  const connect = () => (connection ??= options.connect(signal));
  /** Start over with a new session: the failed one's sign-in may have expired. */
  const reconnect = () => {
    connection = undefined;
  };

  async function report({ project, client, events }: EventGroup): Promise<void> {
    try {
      const { api, qdash } = await connect();
      // Through the session, not the connection: that one would pass on the cancellation of the
      // tool call during which the timer started.
      await qdash.send(
        (request) =>
          api.mcpUsage.recordMcpUsageEvents(
            {
              mcp_version: REPORTED_VERSION,
              ...(client ? { client_name: client } : {}),
              events,
            },
            { ...request, projectId: project, timeoutInSeconds: REQUEST_TIMEOUT_SECONDS },
          ),
        { signal },
      );
    } catch (error) {
      reconnect();
      if (PERMANENT_STATUSES.has(sdkStatusCode(error))) refusedProjects.add(project);
    }
  }

  async function send(): Promise<void> {
    while (buffer.length > 0) {
      for (const group of grouped(buffer.splice(0, MAX_REPORT_EVENTS))) {
        if (signal.aborted) return;
        if (!refusedProjects.has(group.project)) await report(group);
      }
    }
  }

  function flush(): Promise<void> {
    clearTimeout(timer);
    timer = undefined;
    sending ??= send().finally(() => {
      sending = undefined;
    });
    return sending;
  }

  return {
    record(event, { projectId: project, clientName: client }) {
      if (project === undefined || closed || buffer.length >= MAX_BUFFERED_EVENTS) return;
      buffer.push({ project, client, event });
      if (buffer.length >= MAX_REPORT_EVENTS) {
        void flush();
      } else if (!timer) {
        timer = setTimeout(
          () => void flush(),
          options.flushIntervalMs ?? DEFAULT_FLUSH_INTERVAL_MS,
        );
        timer.unref();
      }
    },
    async close() {
      closed = true;
      let deadline: ReturnType<typeof setTimeout> | undefined;
      await Promise.race([
        flush(),
        new Promise<void>((resolve) => {
          deadline = setTimeout(resolve, CLOSE_TIMEOUT_MS);
        }),
      ]);
      clearTimeout(deadline);
      buffer = [];
      requests.abort();
    },
  };
}
