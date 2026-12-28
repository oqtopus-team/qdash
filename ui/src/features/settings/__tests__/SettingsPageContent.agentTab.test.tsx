import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { SettingsPageContent } from "../SettingsPageContent";

const CLAUDE = { provider: "anthropic", name: "claude-neon" };
const GEMINI = { provider: "google", name: "gemini-4-neon" };
const agentConfig = vi.hoisted(() => ({ chatModels: [] as object[] }));

vi.mock("@/client/agent/agent", () => ({
  useGetAgentConfig: () => ({
    data: { data: { chat_models: agentConfig.chatModels } },
    isError: false,
  }),
}));

vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({ user: { username: "olivia" } }),
}));

vi.mock("@/hooks/url-state", () => ({
  useSettingsUrlState: () => ({ tab: "agent", setTab: vi.fn() }),
}));

vi.mock("@/features/project-import/ProjectExportPanel", () => ({
  ProjectExportPanel: () => null,
}));
vi.mock("@/features/project-import/ProjectImportPanel", () => ({
  ProjectImportPanel: () => null,
}));
vi.mock("@/features/settings/AgentIntegrationPanel", () => ({
  AgentIntegrationPanel: () => null,
}));
vi.mock("@/features/settings/ApiAccessTokenPanel", () => ({ ApiAccessTokenPanel: () => null }));
vi.mock("@/features/settings/AppearanceSettingsPanel", () => ({
  AppearanceSettingsPanel: () => null,
}));
vi.mock("@/features/settings/PasswordChangeCard", () => ({ PasswordChangeCard: () => null }));
vi.mock("@/features/settings/ProfileSettingsPanel", () => ({ ProfileSettingsPanel: () => null }));
vi.mock("../AgentInstructionsSettings", () => ({ AgentInstructionsSettings: () => null }));
vi.mock("../AgentSystemPromptView", () => ({ AgentSystemPromptView: () => null }));
vi.mock("../EvaluationModelSettings", () => ({ EvaluationModelSettings: () => null }));
vi.mock("../ProjectSettingsPanel", () => ({ ProjectSettingsPanel: () => null }));

beforeEach(() => {
  localStorage.clear();
  agentConfig.chatModels = [CLAUDE, GEMINI];
});

afterEach(cleanup);

/** The trigger of the chat model select, found through its visible label. */
function chatModelSelect() {
  return screen.getByLabelText("Default chat model");
}

/** Picks an option of the open list; Base UI commits a mouse click only after a pointerdown. */
function pickOption(name: string) {
  const option = screen.getByRole("option", { name });
  fireEvent.pointerDown(option, { pointerType: "mouse" });
  fireEvent.click(option);
}

describe("SettingsPageContent Agent tab", () => {
  it("labels the chat model select and marks the configured default", async () => {
    render(<SettingsPageContent />);

    expect(chatModelSelect().getAttribute("role")).toBe("combobox");
    expect(chatModelSelect().textContent).toContain("claude-neon (default)");
    await expectNoA11yViolations();

    fireEvent.click(chatModelSelect());
    expect(screen.getByRole("option", { name: "claude-neon (default)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "gemini-4-neon" })).toBeTruthy();
    await act(async () => {
      await expectNoA11yViolations();
    });
  });

  it("remembers the chosen chat model", () => {
    render(<SettingsPageContent />);

    fireEvent.click(chatModelSelect());
    pickOption("gemini-4-neon");

    expect(localStorage.getItem("qdash_chat_model_key")).toBe("model:google:gemini-4-neon");
    expect(chatModelSelect().textContent).toContain("gemini-4-neon");
    expect(screen.getByText("google:gemini-4-neon")).toBeTruthy();
  });

  it("describes the chat model select with its help text", () => {
    render(<SettingsPageContent />);

    expect(chatModelSelect()).toHaveAccessibleDescription(
      /Agent sends your messages to this model\./,
    );
  });

  it("disables the chat model select when only one model is configured", async () => {
    agentConfig.chatModels = [CLAUDE];
    render(<SettingsPageContent />);

    expect(chatModelSelect()).toBeDisabled();
    expect(chatModelSelect().textContent).toContain("claude-neon (default)");
    fireEvent.click(chatModelSelect());
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(chatModelSelect()).toHaveAccessibleDescription(/Only one chat model is configured/);
    await expectNoA11yViolations();
  });

  it("shows the no-model label when no chat model has its API key set", () => {
    agentConfig.chatModels = [];
    render(<SettingsPageContent />);

    expect(chatModelSelect()).toBeDisabled();
    expect(chatModelSelect().textContent).toContain("No chat model available");
  });
});
