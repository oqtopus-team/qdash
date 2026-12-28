import { useId, useState } from "react";
import { ExternalLink, Info, KeyRound } from "lucide-react";

import { CopyFeedbackIcon } from "@/components/ui/CopyFeedbackIcon";
import { FeatureUnavailableNotice } from "@/components/ui/FeatureUnavailableNotice";
import { useToast } from "@/components/ui/Toast";
import { ViewSwitch, viewSwitchTabId } from "@/components/ui/ViewSwitch";
import { useProject } from "@/contexts/ProjectContext";
import { useFeatureAvailability } from "@/contexts/RuntimeCapabilitiesContext";
import { useCopiedFeedback } from "@/hooks/useCopiedFeedback";
import { API_BASE_URL } from "@/lib/api/baseUrl";
import { copyText } from "@/lib/utils/clipboard";

import { AgentFeedbackSettings } from "./AgentFeedbackSettings";
import {
  buildPiPrompt,
  buildVerifyPrompt,
  isRemoteHttpsOrigin,
  MCP_AGENTS,
  resolveEndpoints,
  resolveWebOrigin,
  type AgentConnection,
  type ConnectionMode,
  type McpAgentId,
} from "./agentIntegrationPrompts";

const DOCS_URL = "https://oqtopus-team.github.io/qdash/user-guide/agent-integration/";
const PI_DOCS_URL = "https://oqtopus-team.github.io/qdash/user-guide/pi-cli/";

const CONNECTION_MODES: readonly { value: ConnectionMode; label: string }[] = [
  { value: "standard", label: "Standard" },
  { value: "cloudflare", label: "Cloudflare Access" },
];

interface CopyButtonProps {
  text: string;
  label: string;
  /** Accessible name; starts with `label`, which a copy replaces for a moment. */
  ariaLabel: string;
  className: string;
}

function CopyButton({ text, label, ariaLabel, className }: CopyButtonProps) {
  const toast = useToast();
  const { copied, markCopied, resetCopied } = useCopiedFeedback();

  const handleCopy = async () => {
    try {
      await copyText(text);
    } catch {
      resetCopied();
      toast.error("Failed to copy");
      return;
    }
    markCopied();
  };

  return (
    <button
      type="button"
      className={`btn ${copied ? "btn-success" : className}`}
      onClick={handleCopy}
      aria-label={ariaLabel}
    >
      <CopyFeedbackIcon copied={copied} tone="current" data-icon="inline-start" />
      {copied ? "Copied!" : label}
    </button>
  );
}

interface PromptBlockProps {
  title: string;
  /** Who or what the prompt is for, which tells the prompts of the page apart. */
  subject: string;
  prompt: string;
}

/** A read-only prompt with its copy button. */
function PromptBlock({ title, subject, prompt }: PromptBlockProps) {
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-medium">{title}</h3>
        {/* Keyed, so a changed prompt does not keep the confirmation of the previous one. */}
        <CopyButton
          key={prompt}
          text={prompt}
          label="Copy prompt"
          ariaLabel={`Copy prompt for ${subject}`}
          className="btn-primary btn-sm"
        />
      </div>
      <pre
        role="region"
        aria-label={`${title} for ${subject}`}
        // Focusable, so the keyboard can scroll it.
        tabIndex={0}
        className="max-h-80 overflow-auto rounded-box border border-base-300 bg-base-100 p-4 font-mono text-xs whitespace-pre-wrap break-words"
      >
        {prompt}
      </pre>
    </div>
  );
}

function CloudflareAccessNotice({ mode, origin }: { mode: ConnectionMode; origin: string }) {
  if (mode === "cloudflare") {
    return (
      <div role="note" className="alert alert-info alert-soft items-start text-sm">
        <Info className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
        <div className="min-w-0 text-left text-base-content">
          <p className="font-medium">Cloudflare Access needs a service token</p>
          <p>
            Interactive Cloudflare Access browser login does not work for CLI and MCP clients. Ask
            your QDash administrator for a Cloudflare Access service token (
            <code>CF-Access-Client-Id</code> and <code>CF-Access-Client-Secret</code>), then export
            its values as <code>CF_ACCESS_CLIENT_ID</code> and <code>CF_ACCESS_CLIENT_SECRET</code>.
          </p>
        </div>
      </div>
    );
  }
  if (!isRemoteHttpsOrigin(origin)) return null;
  return (
    <p role="note" className="flex items-start gap-2 text-xs text-base-content/60">
      <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
      <span>
        If this QDash is protected by Cloudflare Access (for example behind a Cloudflare Tunnel),
        switch to Cloudflare Access and ask your administrator for a Cloudflare Access service
        token.
      </span>
    </p>
  );
}

function PiCard({ connection }: { connection: AgentConnection }) {
  return (
    <section className="card bg-base-200 shadow-sm" aria-labelledby="agent-integration-pi">
      <div className="card-body gap-4">
        <div className="flex flex-wrap items-center gap-2">
          <h2 id="agent-integration-pi" className="card-title">
            Pi
          </h2>
          <span className="badge badge-primary">Recommended</span>
          <code className="text-xs text-base-content/60">@oqtopus-team/pi-qdash</code>
        </div>
        <p className="text-sm text-base-content/70">
          The native QDash extension for the Pi CLI has the full set of QDash tools, loads QDash
          skills automatically, and asks you to approve writes in the terminal. It does not need
          MCP.
        </p>
        <PromptBlock title="Setup prompt" subject="Pi" prompt={buildPiPrompt(connection)} />
        <a
          href={PI_DOCS_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="link link-primary w-fit text-sm"
        >
          Pi CLI guide
        </a>
      </div>
    </section>
  );
}

function RemoteMcpCard({ connection }: { connection: AgentConnection }) {
  const mcp = useFeatureAvailability("mcp");
  const [agentId, setAgentId] = useState<McpAgentId>("codex");
  const panelId = useId();
  const endpointId = useId();
  const agent = MCP_AGENTS.find((item) => item.id === agentId) ?? MCP_AGENTS[0];

  return (
    <section className="card bg-base-200 shadow-sm" aria-labelledby="agent-integration-mcp">
      <div className="card-body gap-4">
        <div className="flex flex-wrap items-center gap-2">
          <h2 id="agent-integration-mcp" className="card-title">
            Remote MCP
          </h2>
          {mcp.available && <span className="badge badge-success badge-soft">Available</span>}
        </div>
        <p className="text-sm text-base-content/70">
          Connect any other agent that supports the Model Context Protocol (MCP). Remote MCP (
          <code>/mcp</code>) is the recommended MCP option: it stays in sync with this QDash and
          needs no local build. Use local stdio as a fallback.
        </p>

        {mcp.available ? (
          <div className="flex flex-col gap-1">
            <label htmlFor={endpointId} className="text-sm font-medium">
              MCP endpoint
            </label>
            <div className="flex gap-2">
              <input
                id={endpointId}
                type="text"
                readOnly
                value={connection.mcpUrl}
                className="input min-w-0 flex-1 font-mono text-sm"
              />
              <CopyButton
                text={connection.mcpUrl}
                label="Copy"
                ariaLabel="Copy MCP endpoint"
                className="btn-neutral"
              />
            </div>
          </div>
        ) : (
          <FeatureUnavailableNotice title="Remote MCP is not available" reason={mcp.reason}>
            Remote MCP is currently unavailable on this QDash instance. You can still prepare a
            client with the prompts below, or use the local stdio server.
          </FeatureUnavailableNotice>
        )}

        <div className="overflow-x-auto">
          <ViewSwitch
            items={MCP_AGENTS.map(({ id, label }) => ({ value: id, label }))}
            value={agent.id}
            onValueChange={setAgentId}
            ariaLabel="MCP client"
            size="sm"
            className="max-w-none"
            panelId={panelId}
          />
        </div>
        <div
          role="tabpanel"
          id={panelId}
          aria-labelledby={viewSwitchTabId(panelId, agent.id)}
          className="flex flex-col gap-4"
        >
          <div className="text-sm text-base-content/70">
            <p>
              {agent.transport} · <code className="break-all">{agent.configPath}</code>
            </p>
            <p>{agent.note}</p>
          </div>
          <PromptBlock
            title="Setup prompt"
            subject={agent.label}
            prompt={agent.buildPrompt(connection)}
          />
        </div>

        <ul className="list-disc space-y-1 pl-4 text-xs text-base-content/60">
          <li>
            To connect to multiple QDash environments, register each one under a distinct server
            name (for example <code>qdash-prod</code> and <code>qdash-staging</code>) with its own
            token environment variable.
          </li>
          <li>
            QDash workflow skills are served as MCP resources (<code>qdash://skills/...</code>).
            Reviewed write tools need a client that supports MCP Form Elicitation.
          </li>
          <li>
            Cloud-hosted connectors that only support OAuth, such as the standard ChatGPT and
            Claude.ai web connectors, are not supported yet: QDash Remote MCP uses Bearer tokens,
            not OAuth 2.1.
          </li>
        </ul>
      </div>
    </section>
  );
}

function VerifyCard() {
  return (
    <section className="card bg-base-200 shadow-sm" aria-labelledby="agent-integration-verify">
      <div className="card-body gap-4">
        <h2 id="agent-integration-verify" className="card-title">
          Verify connection
        </h2>
        <p className="text-sm text-base-content/70">
          After setup, paste this read-only prompt into Pi or your MCP client to check that it
          reaches QDash.
        </p>
        <PromptBlock
          title="Verification prompt"
          subject="connection check"
          prompt={buildVerifyPrompt()}
        />
      </div>
    </section>
  );
}

interface AgentIntegrationPanelProps {
  onOpenApiTokenTab: () => void;
}

/** Setup guidance for external AI agents: Pi first, then MCP clients. */
export function AgentIntegrationPanel({ onOpenApiTokenTab }: AgentIntegrationPanelProps) {
  const { projectId: currentProjectId } = useProject();
  // Null until edited, so the field follows the current project while it loads.
  const [editedProjectId, setEditedProjectId] = useState<string | null>(null);
  const [mode, setMode] = useState<ConnectionMode>("standard");
  const projectId = editedProjectId ?? currentProjectId ?? "";
  const origin = resolveWebOrigin();
  const connection: AgentConnection = {
    ...resolveEndpoints(origin, API_BASE_URL),
    projectId: projectId.trim(),
    mode,
  };

  return (
    <div className="space-y-6">
      <section
        className="card bg-base-200 shadow-sm"
        aria-labelledby="agent-integration-connection"
      >
        <div className="card-body gap-4">
          <h2 id="agent-integration-connection" className="card-title">
            Agent Integration
          </h2>
          <p className="text-sm text-base-content/70">
            Connect an external AI agent to QDash: paste a setup prompt into the agent and it
            configures itself. The prompts name environment variables and never contain your token.
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className="btn btn-sm" onClick={onOpenApiTokenTab}>
              <KeyRound data-icon="inline-start" aria-hidden="true" />
              Get QDASH_API_TOKEN
            </button>
            <a
              href={DOCS_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="btn btn-ghost btn-sm"
            >
              Documentation
              <ExternalLink data-icon="inline-end" aria-hidden="true" />
            </a>
          </div>
          <div className="grid gap-4 md:grid-cols-2">
            <div className="flex flex-col gap-1">
              <label htmlFor="agent-integration-project-id" className="text-sm font-medium">
                Project ID
              </label>
              <input
                id="agent-integration-project-id"
                type="text"
                className="input w-full font-mono text-sm"
                placeholder="project-id"
                spellCheck={false}
                autoComplete="off"
                aria-describedby="agent-integration-project-id-help"
                value={projectId}
                onChange={(event) => setEditedProjectId(event.target.value)}
              />
              <p id="agent-integration-project-id-help" className="text-xs text-base-content/60">
                Leave empty to use your default project
              </p>
            </div>
            <div className="flex flex-col gap-1">
              <span id="agent-integration-mode" className="text-sm font-medium">
                Connection mode
              </span>
              <div
                role="group"
                aria-labelledby="agent-integration-mode"
                className="tabs tabs-box tabs-sm w-fit"
              >
                {CONNECTION_MODES.map(({ value, label }) => (
                  <button
                    key={value}
                    type="button"
                    aria-pressed={mode === value}
                    className={`tab ${mode === value ? "tab-active" : ""}`}
                    onClick={() => setMode(value)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
          </div>
          <CloudflareAccessNotice mode={mode} origin={origin} />
        </div>
      </section>

      <PiCard connection={connection} />
      <RemoteMcpCard connection={connection} />
      <VerifyCard />
      <AgentFeedbackSettings />
    </div>
  );
}
