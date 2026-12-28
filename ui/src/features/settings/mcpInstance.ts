import type { AgentConnection } from "./agentIntegrationPrompts";

function environmentSlug(value: string) {
  return value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
}

export function suggestedEnvironment(origin: string, env: string): string {
  const configured = environmentSlug(env);
  if (configured) return configured;
  const { hostname, port } = new URL(origin);
  const first = hostname.split(".")[0] ?? "";
  const short = first.match(/^(.+)-qdash$|^qdash-(.+)$/);
  const base = short?.[1] || short?.[2] || hostname;
  return environmentSlug([base, port].filter(Boolean).join("-"));
}

export function validEnvironment(value: string): boolean {
  return /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(value);
}

export function mcpInstance({ environment, mode }: AgentConnection) {
  if (environment !== undefined && !validEnvironment(environment))
    throw new Error("Invalid MCP environment");
  const prefix = environment ? "QDASH_" + environment.toUpperCase().replace(/-/g, "_") + "_" : "";
  const name = environment ? "qdash-" + environment : "qdash";
  const token = prefix ? prefix + "API_TOKEN" : "QDASH_API_TOKEN";
  const clientId = prefix + "CF_ACCESS_CLIENT_ID";
  const secret = prefix + "CF_ACCESS_CLIENT_SECRET";
  return {
    name,
    token,
    clientId,
    secret,
    variables: mode === "cloudflare" ? [token, clientId, secret] : [token],
  };
}

export function codexToml(connection: AgentConnection) {
  const { name, token, clientId, secret } = mcpInstance(connection);
  const { projectId, mode, mcpUrl } = connection;
  return [
    `[mcp_servers.${name}]`,
    `url = ${JSON.stringify(mcpUrl)}`,
    `bearer_token_env_var = "${token}"`,
    ...(projectId ? [`http_headers = { "X-Project-Id" = ${JSON.stringify(projectId)} }`] : []),
    ...(mode === "cloudflare"
      ? [
          `env_http_headers = { "CF-Access-Client-Id" = "${clientId}", "CF-Access-Client-Secret" = "${secret}" }`,
        ]
      : []),
  ].join("\n");
}

/** Read from the terminal only after the whole pasted block has been parsed. */
export function credentialCommands(connection: AgentConnection): string {
  const { variables } = mcpInstance(connection);
  return [
    "{",
    ...variables.map((variable) =>
      [
        `  if [[ -z "\${${variable}+x}" ]]; then`,
        `    printf '${variable}: '`,
        `    IFS= read -r -s ${variable} && export ${variable}`,
        "    printf '\\n'",
        "  fi",
      ].join("\n"),
    ),
    "}",
  ].join("\n");
}
