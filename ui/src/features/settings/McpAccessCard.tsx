import { useId, useState, type ReactNode } from "react";
import { ArrowRight, TriangleAlert } from "lucide-react";

import { linkMcpAccess, unlinkMcpAccess } from "@/client/auth/auth";
import { CopyFeedbackIcon } from "@/components/ui/CopyFeedbackIcon";
import { ViewSwitch, viewSwitchTabId } from "@/components/ui/ViewSwitch";
import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";
import { useRuntimeConfig } from "@/contexts/RuntimeConfigContext";
import { useCopiedFeedback } from "@/hooks/useCopiedFeedback";
import { getApiErrorDetail } from "@/lib/utils/apiError";
import { copyText } from "@/lib/utils/clipboard";
import type { McpAccessStatus } from "@/schemas";

import { suggestedEnvironment } from "./mcpInstance";

interface Props {
  status: McpAccessStatus;
  refresh: () => Promise<unknown>;
}

interface McpServer {
  name: string;
  url: string;
}

interface SignInClient {
  id: string;
  label: string;
  /** What the copy button copies. */
  noun: "command" | "URL";
  setup: (server: McpServer) => string;
  instruction: ReactNode;
}

const SIGN_IN_CLIENTS = [
  {
    id: "codex",
    label: "Codex",
    noun: "command",
    setup: ({ name, url }) => `codex mcp add ${name} --url ${url}`,
    instruction:
      "Run the command in a terminal and approve browser sign-in if prompted. In the Codex app, open Settings → MCP Servers and select Authenticate for this QDash server if shown.",
  },
  {
    id: "claude-code",
    label: "Claude Code",
    noun: "command",
    setup: ({ name, url }) => `claude mcp add --transport http ${name} ${url}`,
    instruction: (
      <>
        Run in a terminal, then run <code>/mcp</code> in Claude Code to sign in with your browser.
      </>
    ),
  },
  {
    id: "opencode",
    label: "OpenCode",
    noun: "command",
    setup: ({ name, url }) => `opencode mcp add ${name} --url ${url}`,
    instruction: (
      <>
        Run in a terminal, then run <code>opencode mcp auth</code> to sign in with your browser.
      </>
    ),
  },
  {
    id: "antigravity",
    label: "Antigravity",
    noun: "command",
    setup: ({ name, url }) => `agy mcp add --type http ${name} ${url}`,
    instruction:
      "Run in a terminal and approve browser sign-in when Antigravity connects to this server.",
  },
  {
    id: "other",
    label: "Other MCP",
    noun: "URL",
    setup: ({ url }) => url,
    instruction: "Use this Streamable HTTP URL in any MCP client that supports OAuth.",
  },
] as const satisfies readonly SignInClient[];

type SignInClientId = (typeof SIGN_IN_CLIENTS)[number]["id"];

const LINK_FAILED =
  "Could not link this account. Check your Cloudflare sign-in and existing links.";

/**
 * A project ID in the characters of an MCP server name. Every other character, and the `_` that
 * escapes it, becomes `_` and its hex code, so two projects never share a name.
 */
function serverNameSuffix(project: string) {
  return project.replace(
    /[^A-Za-z0-9-]/g,
    (char) => "_" + char.charCodeAt(0).toString(16).padStart(2, "0"),
  );
}

/** A lowercase DNS name whose last label starts with a letter, so an IP address never matches. */
const DNS_NAME =
  /^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/;

function isPublicHost(host: string) {
  if (!DNS_NAME.test(host)) return false;
  try {
    // `suggestedEnvironment` parses this URL during render and must not throw.
    return new URL("https://" + host).hostname === host;
  } catch {
    return false;
  }
}

/** Only non-secret, strictly validated components can enter a shell command. */
function mcpServerFor(host: string, env: string, project: string | null): McpServer | null {
  if (!isPublicHost(host) || !project || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(project))
    return null;
  const name = suggestedEnvironment("https://" + host, env).slice(0, 32);
  return {
    name: `qdash-${name}-${serverNameSuffix(project)}`,
    url: `https://${host}/mcp/${project}`,
  };
}

/** Browser sign-in to the project's Remote MCP through Cloudflare Managed OAuth. */
export function McpAccessCard({ status, refresh }: Props) {
  const { username } = useAuth();
  const { currentProject, projectId } = useProject();
  const { env } = useRuntimeConfig();
  const [clientId, setClientId] = useState<SignInClientId>("codex");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const { copied, markCopied, resetCopied } = useCopiedFeedback();
  // The client can change while an account link is pending, so the feedback names its own text.
  const [copiedSetup, setCopiedSetup] = useState("");
  const panelId = useId();
  const client = SIGN_IN_CLIENTS.find((item) => item.id === clientId) ?? SIGN_IN_CLIENTS[0];
  const server = mcpServerFor(status.host ?? "", env, projectId);
  const setup = server ? client.setup(server) : "";
  // Without a verified email (for example, on a network that bypasses Cloudflare Access) there is
  // no identity to compare, so an existing link still stands.
  const conflict = Boolean(status.email) && status.linked && !status.matches;

  function selectClient(next: SignInClientId) {
    setClientId(next);
    setError("");
    resetCopied();
  }

  async function connect() {
    setBusy(true);
    setError("");
    try {
      if (!status.linked) {
        // Link the account shown here, even if Cloudflare signs in another one by now.
        const result = await linkMcpAccess({
          expected_confirmation_id: status.confirmation_id ?? "",
        });
        if (!result.data.matches) throw new Error();
      }
      try {
        await copyText(setup);
        setCopiedSetup(setup);
        markCopied();
      } catch {
        setError(
          status.linked
            ? "Could not copy. Select the text above and copy it manually."
            : "Account linked, but copying failed. Select the text above and copy it manually.",
        );
      }
    } catch (cause) {
      const detail = getApiErrorDetail(cause);
      setError(typeof detail === "string" && detail ? detail : LINK_FAILED);
    } finally {
      await refresh();
      setBusy(false);
    }
  }

  async function unlink() {
    setBusy(true);
    setError("");
    resetCopied();
    try {
      await unlinkMcpAccess();
      await refresh();
    } catch {
      setError("Could not disconnect. Refresh the page and try again.");
    } finally {
      setBusy(false);
    }
  }

  const disconnect = status.linked && (
    <button
      type="button"
      className="btn btn-ghost btn-sm shrink-0 sm:ml-auto"
      aria-label="Disconnect Cloudflare from QDash"
      disabled={busy}
      onClick={unlink}
    >
      Disconnect
    </button>
  );

  return (
    <section className="card bg-base-200 shadow-sm" aria-labelledby="mcp-access-title">
      <div className="card-body gap-4">
        <div className="flex flex-col gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 id="mcp-access-title" className="card-title">
              Connect with browser sign-in
            </h2>
            <span className="badge badge-soft badge-sm">Project permissions</span>
          </div>
          <p className="text-sm break-words text-base-content/80">
            {env || status.host} / {currentProject?.name ?? projectId ?? "Select a project"}
          </p>
        </div>

        {!status.email && !status.linked ? (
          <p className="text-sm">
            Open QDash through Cloudflare Access and sign in with your approved email.
          </p>
        ) : conflict ? (
          <div className="alert alert-warning alert-soft alert-vertical justify-items-start text-left text-sm sm:alert-horizontal">
            <TriangleAlert className="size-4 shrink-0" aria-hidden="true" />
            <p className="text-base-content">
              This QDash account is linked to another Cloudflare identity. Sign in with that
              identity or disconnect first.
            </p>
            {disconnect}
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-box border border-base-300 bg-base-100 px-3 py-2 text-sm">
            {status.linked && (
              <span className="badge badge-success badge-soft badge-sm">Linked</span>
            )}
            {status.email ? (
              <p className="flex min-w-0 flex-wrap items-center gap-x-2">
                <span className="min-w-0 break-all">{status.email}</span>
                <ArrowRight className="size-3.5 shrink-0 text-base-content/60" aria-hidden="true" />
                <span className="sr-only">to QDash account</span>
                <span className="min-w-0 font-medium break-all">{username}</span>
              </p>
            ) : (
              <p className="min-w-0">
                QDash account <span className="font-medium break-all">{username}</span> is already
                linked to a Cloudflare account.
              </p>
            )}
            {disconnect}
          </div>
        )}

        {(status.linked || Boolean(status.email)) &&
          !conflict &&
          (server ? (
            <>
              {status.linked && (
                <div className="space-y-1">
                  <h3 className="text-base font-semibold">Connect another client</h3>
                  <p className="text-sm">
                    Sign in to each client with the same Cloudflare account. Your existing clients
                    stay connected.
                  </p>
                </div>
              )}
              <div className="overflow-x-auto">
                <ViewSwitch
                  items={SIGN_IN_CLIENTS.map(({ id, label }) => ({ value: id, label }))}
                  value={client.id}
                  onValueChange={selectClient}
                  ariaLabel="Browser sign-in client"
                  size="sm"
                  className="max-w-none [&_.tab:not(.tab-active)]:text-base-content/80"
                  panelId={panelId}
                />
              </div>
              <div
                role="tabpanel"
                id={panelId}
                aria-labelledby={viewSwitchTabId(panelId, client.id)}
                className="flex flex-col gap-3"
              >
                <p className="text-sm">{client.instruction}</p>
                <pre className="rounded-box border border-base-300 bg-base-100 p-3 text-xs whitespace-pre-wrap break-all">
                  {setup}
                </pre>
                {client.id === "other" && (
                  <p className="text-xs text-base-content/80">
                    Suggested server name: <code className="break-all">{server.name}</code>
                  </p>
                )}
                <button
                  className="btn btn-primary btn-sm w-fit"
                  type="button"
                  disabled={busy}
                  onClick={connect}
                >
                  <CopyFeedbackIcon
                    copied={copied && copiedSetup === setup}
                    tone="current"
                    data-icon="inline-start"
                  />
                  {copied && copiedSetup === setup
                    ? "Copied!"
                    : status.linked
                      ? `Copy ${client.noun}`
                      : `Link account and copy ${client.noun}`}
                </button>
              </div>
              <p className="text-xs text-base-content/80">
                Clients act with your QDash project permissions. Review each forum post or
                experiment run before approving it.
              </p>
            </>
          ) : (
            <p className="text-sm">Select a project to get the connection command.</p>
          ))}
        {error && (
          <p role="alert" className="text-sm text-error">
            {error}
          </p>
        )}
      </div>
    </section>
  );
}
