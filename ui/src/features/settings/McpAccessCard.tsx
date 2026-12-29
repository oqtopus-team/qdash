import { useState } from "react";

import { linkMcpAccess, unlinkMcpAccess } from "@/client/auth/auth";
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

/** Only non-secret, strictly validated components can enter a shell command. */
function commandFor(host: string, env: string, project: string | null) {
  if (
    !/^[a-z0-9-]+(?:\.[a-z0-9-]+)+$/.test(host) ||
    !project ||
    !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(project)
  )
    return "";
  const name = suggestedEnvironment("https://" + host, env).slice(0, 32);
  return `codex mcp add qdash-${name}-${serverNameSuffix(project)} --url https://${host}/mcp/${project}`;
}

export function McpAccessCard({ status, refresh }: Props) {
  const { username } = useAuth();
  const { currentProject, projectId } = useProject();
  const { env } = useRuntimeConfig();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const { copied, markCopied, resetCopied } = useCopiedFeedback();
  const command = commandFor(status.host ?? "", env, projectId);
  const conflict = status.linked && !status.matches;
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
        await copyText(command);
        markCopied();
      } catch {
        setError("Account linked. Select the command above and copy it manually.");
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
  return (
    <section className="card bg-base-200 shadow-sm" aria-labelledby="mcp-access-title">
      <div className="card-body gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 id="mcp-access-title" className="card-title">
            Connect Codex
          </h2>
          <span className="badge badge-soft">Project permissions</span>
        </div>
        <p className="text-sm">
          <strong>{env || status.host}</strong> /{" "}
          {currentProject?.name ?? projectId ?? "Select a project"}
        </p>
        {!status.email ? (
          <p>Open QDash through Cloudflare Access and sign in with your approved email.</p>
        ) : conflict ? (
          <p>
            This QDash account is linked to another Cloudflare identity. Sign in with that identity
            or disconnect first.
          </p>
        ) : !command ? (
          <p>Select a project to get the connection command.</p>
        ) : (
          <>
            <p className="text-sm">
              {status.matches ? "Linked" : "Link"} <strong>{status.email}</strong> to QDash account{" "}
              <strong>{username}</strong>. Codex uses your QDash project permissions. If writes are
              enabled, review each forum post or experiment run before approving it.
            </p>
            <pre className="rounded-box border border-base-300 bg-base-100 p-3 text-xs whitespace-pre-wrap break-all">
              {command}
            </pre>
            <div>
              <button
                className="btn btn-primary btn-sm"
                type="button"
                disabled={busy}
                onClick={connect}
              >
                {copied
                  ? "Copied!"
                  : status.matches
                    ? "Copy command"
                    : "Link account and copy command"}
              </button>
            </div>
            <p className="text-sm">
              Run the command in a terminal and approve Codex in your browser. If prompted, enter
              the code sent to your email. Restart Codex after setup.
            </p>
          </>
        )}
        {error && (
          <p role="alert" className="text-error">
            {error}
          </p>
        )}
        {status.linked && (
          <div>
            <button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={unlink}>
              Disconnect Cloudflare from QDash
            </button>
          </div>
        )}
      </div>
    </section>
  );
}
