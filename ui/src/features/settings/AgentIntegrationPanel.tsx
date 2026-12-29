import { useId, useState, type ReactNode } from "react";
import { ExternalLink, Info, KeyRound } from "lucide-react";

import { useGetMcpAccess } from "@/client/auth/auth";
import { CopyFeedbackIcon } from "@/components/ui/CopyFeedbackIcon";
import { FeatureUnavailableNotice } from "@/components/ui/FeatureUnavailableNotice";
import { useToast } from "@/components/ui/Toast";
import { ViewSwitch, viewSwitchTabId } from "@/components/ui/ViewSwitch";
import { useProject } from "@/contexts/ProjectContext";
import { useRuntimeConfig } from "@/contexts/RuntimeConfigContext";
import { useFeatureAvailability } from "@/contexts/RuntimeCapabilitiesContext";
import { useCopiedFeedback } from "@/hooks/useCopiedFeedback";
import { API_BASE_URL } from "@/lib/api/baseUrl";
import { copyText } from "@/lib/utils/clipboard";

import {
  credentialCommands,
  codexToml,
  mcpInstance,
  suggestedEnvironment,
  validEnvironment,
} from "./mcpInstance";
import { McpAccessCard } from "./McpAccessCard";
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
  type McpAgent,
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
  /** Accessible name; starts with `label`. After a copy, "Copied!" precedes it, as shown. */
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
      aria-label={copied ? `Copied! — ${ariaLabel}` : ariaLabel}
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
  /** Shown before the copy button. */
  actions?: ReactNode;
}

/** A read-only prompt with its copy button. */
function PromptBlock({ title, subject, prompt, actions }: PromptBlockProps) {
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-medium">{title}</h3>
        <div className="flex flex-wrap items-center gap-2">
          {actions}
          {/* Keyed, so a changed prompt does not keep the confirmation of the previous one. */}
          <CopyButton
            key={prompt}
            text={prompt}
            label="Copy prompt"
            ariaLabel={`Copy prompt for ${subject}`}
            className="btn-primary btn-sm"
          />
        </div>
      </div>
      <pre
        role="region"
        aria-label={`${title} for ${subject}`}
        // Focusable, so the keyboard can scroll it.
        tabIndex={0}
        className="max-h-64 overflow-auto rounded-box border border-base-300 bg-base-100 p-4 font-mono text-xs whitespace-pre-wrap break-words"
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
            Browser login does not work with manual setup. Ask your QDash administrator for a
            Cloudflare Access service token (<code>CF-Access-Client-Id</code> and{" "}
            <code>CF-Access-Client-Secret</code>).
          </p>
        </div>
      </div>
    );
  }
  if (!isRemoteHttpsOrigin(origin)) return null;
  return (
    <p role="note" className="text-xs text-base-content/80">
      If Cloudflare Access protects this QDash, switch to Cloudflare Access mode.
    </p>
  );
}

type SetupClientId = "pi" | McpAgentId;

const SETUP_CLIENTS: readonly { value: SetupClientId; label: string }[] = [
  { value: "pi", label: "Pi" },
  ...MCP_AGENTS.map(({ id, label }) => ({ value: id, label })),
];

/**
 * The choices of the manual setup. The panel holds them, because a new check of the browser
 * sign-in unmounts the card.
 */
function useManualSetup() {
  const { projectId: currentProjectId } = useProject();
  const { env } = useRuntimeConfig();
  const [clientId, setClientId] = useState<SetupClientId>("pi");
  const [mode, setMode] = useState<ConnectionMode>("standard");
  // Null until edited, so the field follows the current project while it loads.
  const [editedProjectId, setEditedProjectId] = useState<string | null>(null);
  const [editedEnvironment, setEditedEnvironment] = useState<string | null>(null);
  const origin = resolveWebOrigin();
  const endpoints = resolveEndpoints(origin, API_BASE_URL);
  return {
    origin,
    endpoints,
    clientId,
    setClientId,
    mode,
    setMode,
    projectId: editedProjectId ?? currentProjectId ?? "",
    setProjectId: setEditedProjectId,
    environment: editedEnvironment ?? suggestedEnvironment(endpoints.mcpUrl, env),
    setEnvironment: setEditedEnvironment,
  };
}

function PiSetup({ connection }: { connection: AgentConnection | null }) {
  return (
    <>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-base-content/80">
        <span className="badge badge-primary badge-sm">Recommended</span>
        <p className="grow-0">
          Native extension <code>@oqtopus-team/pi-qdash</code> with every QDash tool, no MCP needed.
        </p>
        <a
          href={PI_DOCS_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="link link-primary"
        >
          Pi CLI guide
        </a>
      </div>
      {connection && (
        <PromptBlock title="Setup prompt" subject="Pi" prompt={buildPiPrompt(connection)} />
      )}
    </>
  );
}

function McpEndpoint({ url }: { url: string }) {
  const id = useId();
  const mcp = useFeatureAvailability("mcp");
  if (!mcp.available) {
    return (
      <FeatureUnavailableNotice title="Remote MCP is not available" reason={mcp.reason}>
        You can still prepare a client with the prompt below, or use the local stdio server.
      </FeatureUnavailableNotice>
    );
  }
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="text-sm font-medium">
        MCP endpoint
      </label>
      <div className="flex gap-2">
        <input
          id={id}
          type="text"
          readOnly
          value={url}
          className="input input-sm min-w-0 flex-1 font-mono"
        />
        <CopyButton text={url} label="Copy" ariaLabel="Copy MCP endpoint" className="btn-sm" />
      </div>
    </div>
  );
}

function McpCredentials({ connection }: { connection: AgentConnection }) {
  return (
    <div className="flex flex-col gap-2 text-sm">
      <h3 className="font-medium">Credentials</h3>
      <p className="text-base-content/80">
        Set these variables in the environment that starts the client. Never paste their values into
        chat.
      </p>
      <ul className="flex flex-col gap-1 text-xs">
        {mcpInstance(connection).variables.map((variable) => (
          <li key={variable}>
            <code className="break-all">{variable}</code>
          </li>
        ))}
      </ul>
      <details>
        <summary className="w-fit cursor-pointer">macOS and Linux shell export</summary>
        <p className="mt-2 text-base-content/80">
          Run this in Bash or Zsh, enter each value at the hidden prompt, then start the client from
          that terminal. Fully quit a desktop app first. Existing variables are kept.
        </p>
        <pre className="mt-2 rounded-box border border-base-300 bg-base-100 p-3 text-xs whitespace-pre-wrap break-all">
          {credentialCommands(connection)}
        </pre>
      </details>
    </div>
  );
}

function McpSetup({ agent, connection }: { agent: McpAgent; connection: AgentConnection | null }) {
  return (
    <>
      <div className="text-sm text-base-content/80">
        <p>
          {agent.transport} · <code className="break-all">{agent.configPath}</code>
        </p>
        <p>{agent.note}</p>
      </div>
      {connection && (
        <>
          <McpCredentials connection={connection} />
          <PromptBlock
            title="Setup prompt"
            subject={agent.label}
            prompt={agent.buildPrompt(connection)}
            actions={
              agent.id === "codex" && (
                <CopyButton
                  key={codexToml(connection)}
                  text={codexToml(connection)}
                  label="Copy TOML"
                  ariaLabel="Copy TOML for Codex"
                  className="btn-sm"
                />
              )
            }
          />
          <details>
            <summary className="w-fit cursor-pointer text-sm">
              Verify connection after restart
            </summary>
            <div className="mt-3">
              <PromptBlock
                title="Verification prompt"
                subject="connection check"
                prompt={buildVerifyPrompt(connection)}
              />
            </div>
          </details>
        </>
      )}
    </>
  );
}

interface ManualSetupCardProps {
  title: string;
  setup: ReturnType<typeof useManualSetup>;
  onOpenApiTokenTab: () => void;
}

/** Token-based setup of one client at a time: Pi first, then the MCP clients. */
function ManualSetupCard({ title, setup, onOpenApiTokenTab }: ManualSetupCardProps) {
  const id = useId();
  const panelId = `${id}-panel`;
  const agent = MCP_AGENTS.find((item) => item.id === setup.clientId);
  const { mode, environment } = setup;
  const projectId = setup.projectId.trim();
  const validProject = !projectId || /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(projectId);
  const validName = validEnvironment(environment);
  const base: AgentConnection = { ...setup.endpoints, projectId, mode };

  return (
    <section className="card bg-base-200 shadow-sm" aria-labelledby={`${id}-title`}>
      <div className="card-body gap-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id={`${id}-title`} className="card-title">
            {title}
          </h2>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className="btn btn-sm" onClick={onOpenApiTokenTab}>
              <KeyRound data-icon="inline-start" aria-hidden="true" />
              Get API token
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
        </div>

        <div className="overflow-x-auto">
          <ViewSwitch
            items={SETUP_CLIENTS}
            value={setup.clientId}
            onValueChange={setup.setClientId}
            ariaLabel="Client"
            size="sm"
            className="max-w-none [&_.tab:not(.tab-active)]:text-base-content/80"
            panelId={panelId}
          />
        </div>

        <div
          role="tabpanel"
          id={panelId}
          aria-labelledby={viewSwitchTabId(panelId, setup.clientId)}
          className="flex flex-col gap-5"
        >
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            <div className="flex flex-col gap-1">
              <label htmlFor={`${id}-project`} className="text-sm font-medium">
                Project ID
              </label>
              <input
                id={`${id}-project`}
                type="text"
                className="input input-sm w-full font-mono"
                placeholder="project-id"
                spellCheck={false}
                autoComplete="off"
                aria-describedby={`${id}-project-help`}
                aria-invalid={!validProject}
                value={setup.projectId}
                onChange={(event) => setup.setProjectId(event.target.value)}
              />
              <p
                id={`${id}-project-help`}
                className={`text-xs ${validProject ? "text-base-content/80" : "text-error"}`}
              >
                {validProject
                  ? "Leave empty to use your default project"
                  : "Enter a valid project ID from Settings → Project"}
              </p>
            </div>
            <div className="flex flex-col gap-1">
              <span id={`${id}-mode`} className="text-sm font-medium">
                Connection mode
              </span>
              <div
                role="group"
                aria-labelledby={`${id}-mode`}
                className="tabs tabs-box tabs-sm w-fit"
              >
                {CONNECTION_MODES.map(({ value, label }) => (
                  <button
                    key={value}
                    type="button"
                    aria-pressed={mode === value}
                    className={`tab ${mode === value ? "tab-active" : "text-base-content/80"}`}
                    onClick={() => setup.setMode(value)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            {agent && (
              <div className="flex flex-col gap-1">
                <label htmlFor={`${id}-environment`} className="text-sm font-medium">
                  Environment name
                </label>
                <input
                  id={`${id}-environment`}
                  type="text"
                  className="input input-sm w-full font-mono"
                  autoCapitalize="none"
                  autoComplete="off"
                  spellCheck={false}
                  aria-describedby={`${id}-environment-help`}
                  aria-invalid={!validName}
                  value={environment}
                  onChange={(event) => setup.setEnvironment(event.target.value)}
                />
                <p
                  id={`${id}-environment-help`}
                  className={`text-xs ${validName ? "text-base-content/80" : "text-error"}`}
                >
                  {validName ? (
                    <>
                      Server <code className="break-all">{`qdash-${environment}`}</code>. Choose a
                      distinct name for each instance and project.
                    </>
                  ) : (
                    "Use lowercase letters and digits separated by single hyphens, e.g. lobster-lab"
                  )}
                </p>
              </div>
            )}
          </div>
          <CloudflareAccessNotice mode={mode} origin={setup.origin} />
          {agent ? (
            <>
              <McpEndpoint url={base.mcpUrl} />
              <McpSetup
                agent={agent}
                connection={validProject && validName ? { ...base, environment } : null}
              />
            </>
          ) : (
            <PiSetup connection={validProject ? base : null} />
          )}
        </div>
      </div>
    </section>
  );
}

interface AgentIntegrationPanelProps {
  onOpenApiTokenTab: () => void;
}

/** Setup guidance for external AI agents: browser sign-in when configured, then manual setup. */
export function AgentIntegrationPanel({ onOpenApiTokenTab }: AgentIntegrationPanelProps) {
  const { projectId } = useProject();
  const access = useGetMcpAccess({ query: { retry: false, staleTime: 0, gcTime: 0 } });
  const setup = useManualSetup();
  const status = access.data?.data;
  return (
    <div className="space-y-6">
      {access.isError && (
        <div role="alert" className="alert alert-error alert-vertical text-sm sm:alert-horizontal">
          <span>
            Could not check whether browser sign-in is available. Retry, or use the manual setup.
          </span>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => void access.refetch()}
            disabled={access.isFetching}
          >
            Retry
          </button>
        </div>
      )}
      {access.isLoading ? (
        <p role="status">Checking connection options…</p>
      ) : status?.host ? (
        <>
          <McpAccessCard key={projectId} status={status} refresh={access.refetch} />
          <details>
            <summary className="w-fit cursor-pointer text-sm font-medium">
              Manual setup &amp; other clients
            </summary>
            <div className="mt-4">
              <ManualSetupCard
                title="Manual setup"
                setup={setup}
                onOpenApiTokenTab={onOpenApiTokenTab}
              />
            </div>
          </details>
        </>
      ) : (
        <ManualSetupCard
          title="Agent Integration"
          setup={setup}
          onOpenApiTokenTab={onOpenApiTokenTab}
        />
      )}
      <AgentFeedbackSettings />
    </div>
  );
}
