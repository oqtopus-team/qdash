import { useEffect } from "react";
import { Cpu, TriangleAlert } from "lucide-react";

import { ProjectExportPanel } from "@/features/project-import/ProjectExportPanel";
import { ProjectImportPanel } from "@/features/project-import/ProjectImportPanel";
import { AgentIntegrationPanel } from "@/features/settings/AgentIntegrationPanel";
import { ApiAccessTokenPanel } from "@/features/settings/ApiAccessTokenPanel";
import { AppearanceSettingsPanel } from "@/features/settings/AppearanceSettingsPanel";
import { PasswordChangeCard } from "@/features/settings/PasswordChangeCard";
import { ProfileSettingsPanel } from "@/features/settings/ProfileSettingsPanel";
import { FeatureUnavailableNotice } from "@/components/ui/FeatureUnavailableNotice";
import { PageContainer } from "@/components/ui/PageContainer";
import { PageHeader } from "@/components/ui/PageHeader";
import { Select } from "@/components/ui/Select";
import { useAuth } from "@/contexts/AuthContext";
import { useFeatureAvailability } from "@/contexts/RuntimeCapabilitiesContext";
import { useSettingsUrlState } from "@/hooks/url-state";
import { IS_DEMO_MODE } from "@/lib/demo/demoMode";
import { useChatModelSelection } from "@/hooks/useChatModelSelection";

import { AgentInstructionsSettings } from "./AgentInstructionsSettings";
import { AgentSystemPromptView } from "./AgentSystemPromptView";
import { EvaluationModelSettings } from "./EvaluationModelSettings";
import { ProjectSettingsPanel } from "./ProjectSettingsPanel";

/** Agent settings for the chat and evaluation models, custom instructions and system prompt. */
function AgentSettingsPanel() {
  const { options, selected, select, status, unavailableModel } = useChatModelSelection();
  const agent = useFeatureAvailability("agent_runtime");
  const effective = selected.resolvedModel;
  const canSwitch = status === "ready" && options.length > 1;

  return (
    <div className="card bg-base-200 shadow-sm" key="agent">
      <div className="card-body">
        <h2 className="card-title mb-4">Agent Settings</h2>
        <div className="flex flex-col gap-6">
          {!agent.available && (
            <FeatureUnavailableNotice title="Agent is not available" reason={agent.reason}>
              These settings apply once the server has an Agent Runtime.
            </FeatureUnavailableNotice>
          )}
          <div className="flex flex-col gap-3">
            <label className="text-sm font-medium" htmlFor="agent-chat-model">
              Default chat model
            </label>
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
              <Select
                id="agent-chat-model"
                className="sm:max-w-md"
                options={options.map((option) => ({
                  value: option.key,
                  label:
                    option.isConfiguredDefault && status === "ready"
                      ? `${option.label} (default)`
                      : option.label,
                }))}
                value={selected.key}
                onValueChange={(key) => {
                  if (key !== null) select(key);
                }}
                disabled={!canSwitch}
                aria-describedby="agent-chat-model-help"
              />
              {effective && (
                <div className="badge badge-neutral gap-1 w-fit">
                  <Cpu className="h-3 w-3" />
                  {effective.provider}
                </div>
              )}
            </div>
            <p id="agent-chat-model-help" className="text-sm text-base-content/60">
              {status === "loading"
                ? "Loading the configured chat models…"
                : status === "error"
                  ? "Could not load the chat models. Chats use the configured default model."
                  : status === "none"
                    ? "No chat model is available: none of the models in chat_models has its API key set. An operator sets one in .env and recreates the agent-runtime container."
                    : options.length > 1
                      ? "Agent sends your messages to this model. You can also switch it from the chat input. The choices come from chat_models in chat.yaml."
                      : "Only one chat model is configured, so there is nothing to switch to. An operator can offer more by adding entries to chat_models in chat.yaml."}
            </p>
            {unavailableModel && (
              <div role="status" className="alert alert-warning alert-soft text-sm">
                <span>
                  Your previous choice, <span className="font-mono">{unavailableModel}</span>, is no
                  longer configured. Chats use {selected.label} instead.
                </span>
              </div>
            )}
          </div>

          <div className="bg-base-100 rounded-lg p-4">
            <div className="text-xs font-medium text-base-content/50 mb-2">
              Model for new messages
            </div>
            <div className="font-mono text-sm break-all">
              {effective ? `${effective.provider}:${effective.name}` : selected.label}
            </div>
          </div>

          <EvaluationModelSettings />

          <div className="divider my-0" />

          <AgentInstructionsSettings />

          <AgentSystemPromptView />
        </div>
      </div>
    </div>
  );
}

/** Settings page with tabs for appearance, project, Agent, account and API token settings. */
export function SettingsPageContent() {
  const { user } = useAuth();
  const { tab, setTab: setActiveTab } = useSettingsUrlState();
  // The demo has no API or MCP endpoint: these panels would point at the host of the page.
  const activeTab = IS_DEMO_MODE && (tab === "api" || tab === "integrations") ? "appearance" : tab;
  const mustChangePassword = user?.must_change_password === true;

  // A temporary password sends the user to the Account tab first.
  useEffect(() => {
    if (mustChangePassword) setActiveTab("account", { replace: true });
  }, [mustChangePassword, setActiveTab]);

  return (
    <PageContainer>
      <PageHeader
        title="Settings"
        description={
          IS_DEMO_MODE
            ? "Appearance, project, Agent and account"
            : "Appearance, project, Agent, agent integration, account and API tokens"
        }
      />
      {mustChangePassword && (
        <div role="alert" className="alert alert-warning sm:alert-horizontal mb-4 sm:mb-6 text-sm">
          <TriangleAlert className="size-5 shrink-0" aria-hidden="true" />
          <span>
            You are signed in with a temporary password. Change it before using other pages.
          </span>
          {activeTab !== "account" && (
            <button type="button" className="btn btn-sm" onClick={() => setActiveTab("account")}>
              Go to Account
            </button>
          )}
        </div>
      )}
      <div className="w-full gap-8">
        <div className="tabs tabs-box mb-4 sm:mb-6 w-full sm:w-fit overflow-x-auto flex-nowrap">
          <a
            className={`tab ${activeTab === "appearance" ? "tab-active" : ""}`}
            onClick={() => setActiveTab("appearance")}
          >
            Appearance
          </a>
          <a
            className={`tab ${activeTab === "project" ? "tab-active" : ""}`}
            onClick={() => setActiveTab("project")}
          >
            Project
          </a>
          <a
            className={`tab ${activeTab === "agent" ? "tab-active" : ""}`}
            onClick={() => setActiveTab("agent")}
          >
            Agent
          </a>
          {!IS_DEMO_MODE && (
            <button
              type="button"
              className={`tab ${activeTab === "integrations" ? "tab-active" : ""}`}
              onClick={() => setActiveTab("integrations")}
            >
              Agent Integration
            </button>
          )}
          <a
            className={`tab ${activeTab === "account" ? "tab-active" : ""}`}
            onClick={() => setActiveTab("account")}
          >
            Account
          </a>
          {!IS_DEMO_MODE && (
            <a
              className={`tab ${activeTab === "api" ? "tab-active" : ""}`}
              onClick={() => setActiveTab("api")}
            >
              API Token
            </a>
          )}
        </div>
        <div className="w-full h-full space-y-6">
          {activeTab === "appearance" ? (
            <AppearanceSettingsPanel />
          ) : activeTab === "project" ? (
            <>
              <ProjectSettingsPanel />
              <ProjectExportPanel />
              <ProjectImportPanel />
            </>
          ) : activeTab === "agent" ? (
            <AgentSettingsPanel />
          ) : activeTab === "integrations" ? (
            <AgentIntegrationPanel onOpenApiTokenTab={() => setActiveTab("api")} />
          ) : activeTab === "account" ? (
            <div className="space-y-4" key="account">
              {/* Keyed siblings, so the reorder after a password change moves the cards instead
                  of remounting them and losing unsaved profile edits. */}
              {mustChangePassword
                ? [<PasswordChangeCard key="password" />, <ProfileSettingsPanel key="profile" />]
                : [<ProfileSettingsPanel key="profile" />, <PasswordChangeCard key="password" />]}
            </div>
          ) : (
            <ApiAccessTokenPanel />
          )}
        </div>
      </div>
    </PageContainer>
  );
}
