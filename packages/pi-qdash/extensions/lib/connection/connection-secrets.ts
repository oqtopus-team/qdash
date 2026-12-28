/**
 * The credentials a QDash connection holds, and keeping them out of text: the configured ones,
 * and the bearer tokens a session sends or is issued while it runs.
 */
import type { QDashConfig } from "@oqtopus-team/qdash-sdk";

type Environment = Readonly<Record<string, string | undefined>>;

const REDACTED = "[redacted]";

/** The credentials of `config` that output must never show. */
export function configSecrets(config: QDashConfig, env: Environment): string[] {
  const password = config.username && config.passwordEnv ? env[config.passwordEnv] : undefined;
  return [config.apiToken, config.cfAccessClientSecret, password].filter(
    (secret): secret is string => typeof secret === "string" && secret.length > 0,
  );
}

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
  const forms = [...new Set([...secrets].filter((secret) => secret.length > 0).flatMap(secretForms))].sort(
    (a, b) => b.length - a.length,
  );
  if (forms.length === 0) return text;
  return text.replace(new RegExp(forms.map(regexLiteral).join("|"), "g"), REDACTED);
}

function bearerToken(headers: Headers): string | undefined {
  const match = /^Bearer\s+(.+)$/is.exec(headers.get("authorization") ?? "");
  const token = match?.[1]?.trim();
  return token ? token : undefined;
}

function requestPath(input: Request | string | URL): string {
  const url = input instanceof Request ? input.url : String(input);
  try {
    return new URL(url).pathname;
  } catch {
    return url;
  }
}

/**
 * A fetch that adds to `secrets` every bearer token sent through it and every `access_token`
 * a sign-in (`/auth/login`) returns, so that tokens issued after startup, such as a
 * username/password sign-in's, are scrubbed like the configured ones.
 */
export function secretTrackingFetch(base: typeof fetch, secrets: Set<string>): typeof fetch {
  const record = (token: unknown) => {
    if (typeof token === "string" && token.length > 0) secrets.add(token);
  };
  return (async (input: Request | string | URL, init?: RequestInit): Promise<Response> => {
    if (input instanceof Request) record(bearerToken(input.headers));
    if (init?.headers) record(bearerToken(new Headers(init.headers)));
    const response = await base(input, init);
    if (requestPath(input).endsWith("/auth/login")) {
      try {
        const body: unknown = await response.clone().json();
        if (typeof body === "object" && body !== null && "access_token" in body) {
          record(body.access_token);
        }
      } catch {
        // Not JSON: there is no token to learn, and the SDK reports the failed sign-in.
      }
    }
    return response;
  }) as typeof fetch;
}
