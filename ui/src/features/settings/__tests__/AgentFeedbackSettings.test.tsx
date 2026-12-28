import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { AgentFeedbackSettings } from "@/features/settings/AgentFeedbackSettings";
import type { AgentFeedbackPolicyResponse } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

const mocks = vi.hoisted(() => ({
  projectId: "proj-1" as string | null,
  getPolicy: vi.fn(),
  updatePolicy: vi.fn(),
  success: vi.fn(),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ projectId: mocks.projectId }),
}));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({ success: mocks.success }) }));
vi.mock("@/client/forum/forum", async () => {
  const { useMutation, useQuery } = await import("@tanstack/react-query");
  const key = ["/forum/agent-feedback/policy"];
  return {
    getGetAgentFeedbackPolicyQueryKey: () => key,
    useGetAgentFeedbackPolicy: ({ query }: { query: { enabled: boolean } }) =>
      useQuery({ queryKey: key, queryFn: () => mocks.getPolicy(), retry: false, ...query }),
    useUpdateAgentFeedbackPolicy: () =>
      useMutation({ mutationFn: (variables: unknown) => mocks.updatePolicy(variables) }),
  };
});

const OPT_IN = /posted automatically to this project's Forum, where all project members can read/;

function policy(
  user_mode: AgentFeedbackPolicyResponse["user_mode"],
  deployment_enabled = true,
): { data: AgentFeedbackPolicyResponse } {
  return {
    data: { user_mode, mode: deployment_enabled ? user_mode : "off", deployment_enabled },
  };
}

function renderSettings() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <AgentFeedbackSettings />
    </QueryClientProvider>,
  );
}

const radio = (name: RegExp) => screen.findByRole("radio", { name });
const saveButton = () => screen.getByRole("button", { name: "Save" });

describe("AgentFeedbackSettings", () => {
  beforeEach(() => {
    mocks.projectId = "proj-1";
    mocks.getPolicy.mockResolvedValue(policy("ask"));
  });

  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
  });

  it("shows the saved mode with nothing to save", async () => {
    const { container } = renderSettings();

    expect(await radio(/Ask before posting/)).toBeChecked();
    expect(screen.getAllByRole("radio")).toHaveLength(3);
    expect(saveButton()).toBeDisabled();
    expect(screen.queryByText(OPT_IN)).toBeNull();
    expect(screen.queryByRole("note")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("explains Auto-post before the user opts in by saving it", async () => {
    mocks.updatePolicy.mockImplementation(async () => {
      mocks.getPolicy.mockResolvedValue(policy("auto"));
      return policy("auto");
    });
    const { container } = renderSettings();

    fireEvent.click(await radio(/Auto-post/));

    expect(screen.getByText(OPT_IN)).toHaveTextContent(/Slack notification for new Forum threads/);
    expect(mocks.updatePolicy).not.toHaveBeenCalled();
    await expectNoA11yViolations(container);

    fireEvent.click(saveButton());

    await waitFor(() => expect(mocks.success).toHaveBeenCalledWith("Agent feedback mode saved"));
    expect(mocks.updatePolicy).toHaveBeenCalledExactlyOnceWith({ data: { mode: "auto" } });
    expect(await radio(/Auto-post/)).toBeChecked();
    await waitFor(() => expect(saveButton()).toBeDisabled());
  });

  it("keeps the choice and shows the error when saving fails", async () => {
    mocks.updatePolicy.mockRejectedValue(new Error("No membership"));
    renderSettings();

    fireEvent.click(await radio(/Off/));
    fireEvent.click(saveButton());

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(await radio(/Off/)).toBeChecked();
    await waitFor(() => expect(saveButton()).toBeEnabled());
    expect(mocks.success).not.toHaveBeenCalled();
  });

  it("says when the deployment disables feedback, and keeps the user's own mode", async () => {
    mocks.getPolicy.mockResolvedValue(policy("auto", false));
    const { container } = renderSettings();

    expect(await screen.findByRole("note")).toHaveTextContent(
      /disabled by this deployment \(QDASH_MCP_FEEDBACK=0\)/,
    );
    expect(await radio(/Auto-post/)).toBeChecked();
    await expectNoA11yViolations(container);
  });

  it("reports a mode that could not be loaded", async () => {
    mocks.getPolicy.mockRejectedValue(new Error("down"));
    renderSettings();

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByRole("radio")).toBeNull();
  });

  it("asks for nothing before a project is known", () => {
    mocks.projectId = null;
    renderSettings();

    expect(mocks.getPolicy).not.toHaveBeenCalled();
  });
});
