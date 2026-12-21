/**
 * What the endpoint still admits while the server drains for a shutdown.
 *
 * A draining server starts no new work: no session is created and no request runs. A call
 * already running may still be waiting on its client, though: a reviewed write waits for the
 * user's answer to its approval, which the client sends back as a JSON-RPC response in a POST
 * of its own, and a client may cancel the call with `notifications/cancelled`. Refusing those
 * would leave the call waiting until the shutdown forces the process down. So, within a
 * session its caller owns, a POST that holds only responses and cancellations is still
 * answered, and DELETE may still end the session; every other request is refused.
 */
import type { IncomingMessage } from "node:http";

import {
  isJSONRPCErrorResponse,
  isJSONRPCNotification,
  isJSONRPCResultResponse,
} from "@modelcontextprotocol/sdk/types.js";

/** Whether `message` only answers or cancels work that is already running. */
function finishesRunningWork(message: unknown): boolean {
  if (isJSONRPCResultResponse(message) || isJSONRPCErrorResponse(message)) return true;
  return isJSONRPCNotification(message) && message.method === "notifications/cancelled";
}

/** Whether a POST body, one message or a batch, may be answered while draining. */
export function admittedWhileDraining(body: unknown): boolean {
  const messages = Array.isArray(body) ? body : [body];
  return messages.length > 0 && messages.every(finishesRunningWork);
}

/**
 * Read a JSON request body of at most `maxBytes`; undefined when it is larger, unreadable, or
 * not JSON. The caller hands the parsed body to the transport, which then reads nothing itself.
 */
export async function readJsonBody(
  req: IncomingMessage,
  maxBytes: number,
): Promise<{ readonly body: unknown } | undefined> {
  const chunks: Buffer[] = [];
  let size = 0;
  try {
    // Read to the end even past the limit, so the refusal can still be sent on this socket.
    for await (const chunk of req) {
      const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk));
      size += buffer.length;
      if (size <= maxBytes) chunks.push(buffer);
    }
    if (size > maxBytes) return undefined;
    return { body: JSON.parse(Buffer.concat(chunks).toString("utf8")) as unknown };
  } catch {
    return undefined;
  }
}
