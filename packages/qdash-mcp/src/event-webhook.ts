import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import { resolve4 } from "node:dns/promises";
import { request } from "node:https";
import { isIPv4 } from "node:net";

export function callbackUrl(value: string, host: string | undefined): URL {
  const url = new URL(value);
  if (
    url.protocol !== "https:" ||
    (host !== undefined && url.host !== host) ||
    url.port ||
    url.username ||
    url.password ||
    url.hash ||
    !/^[a-z0-9.-]+$/.test(url.hostname) ||
    !url.hostname.includes(".") ||
    isIPv4(url.hostname)
  )
    throw new Error("Invalid callback");
  return url;
}

export function publicAddress(ip: string): boolean {
  const [a, b, c] = ip.split(".").map(Number);
  return (
    isIPv4(ip) &&
    a > 0 &&
    a < 224 &&
    a !== 10 &&
    a !== 127 &&
    !(a === 100 && b >= 64 && b <= 127) &&
    !(a === 169 && b === 254) &&
    !(a === 172 && b >= 16 && b <= 31) &&
    !(a === 192 && (b === 168 || b === 0 || (b === 88 && c === 99))) &&
    !(a === 198 && (b === 18 || b === 19 || (b === 51 && c === 100))) &&
    !(a === 203 && b === 0 && c === 113)
  );
}

export type Post = (
  url: URL,
  body: string,
  headers: Record<string, string>,
) => Promise<{ status: number; body: string }>;

// Pin the socket to this answer, including on retries. No proxy or redirect handling.
export const postWebhook: Post = async (url, body, headers) => {
  const signal = AbortSignal.timeout(10000);
  const address = (await resolve4(url.hostname)).find(publicAddress);
  if (!address) throw new Error("No public callback address");
  return new Promise((resolve, reject) => {
    const req = request(
      {
        hostname: address,
        servername: url.hostname,
        agent: false,
        method: "POST",
        path: url.pathname + url.search,
        signal,
        headers: { ...headers, Host: url.hostname },
      },
      (res) => {
        const status = res.statusCode ?? 0;
        // A delivery only needs status. Bound the verification response separately.
        if (JSON.parse(body).type !== "verification" || status < 200 || status >= 300) {
          resolve({ status, body: "" });
          res.destroy();
          return;
        }
        let reply = "";
        res.on("error", reject);
        res.on("data", (chunk: Buffer) => {
          if (reply.length + chunk.length > 4096) {
            res.destroy();
            reject(new Error("Oversized reply"));
            return;
          }
          reply += chunk.toString();
        });
        res.on("end", () => resolve({ status, body: reply }));
      },
    );
    req.on("error", reject);
    req.end(body);
  });
};

export interface Destination {
  id: string;
  url: string;
  secret: string;
  previous?: { secret: string; until: number };
}

export function signedPost(
  post: Post,
  host: string | undefined,
  target: Destination,
  id: string,
  payload: object,
) {
  const timestamp = String(Math.floor(Date.now() / 1000));
  const body = JSON.stringify(payload);
  const keys = [target.secret];
  if (target.previous && target.previous.until > Date.now()) keys.push(target.previous.secret);
  const signatures = keys.map(
    (key) =>
      "v1," +
      createHmac("sha256", Buffer.from(key.slice(6), "base64"))
        .update(id + "." + timestamp + "." + body)
        .digest("base64"),
  );
  return post(callbackUrl(target.url, host), body, {
    "Content-Type": "application/json",
    "webhook-id": id,
    "webhook-timestamp": timestamp,
    "webhook-signature": signatures.join(" "),
    "X-MCP-Subscription-Id": target.id,
  });
}

export async function challenge(post: Post, host: string | undefined, target: Destination) {
  const value = randomBytes(32).toString("hex");
  const reply = await signedPost(
    post,
    host,
    target,
    "msg_verification_" + randomBytes(16).toString("hex"),
    {
      type: "verification",
      challenge: value,
    },
  );
  if (reply.status < 200 || reply.status >= 300) return false;
  const echo = JSON.parse(reply.body)?.challenge;
  return (
    typeof echo === "string" &&
    Buffer.byteLength(echo) === value.length &&
    timingSafeEqual(Buffer.from(echo), Buffer.from(value))
  );
}
