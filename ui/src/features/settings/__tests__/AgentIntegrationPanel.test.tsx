import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { RuntimeConfigProvider } from "@/contexts/RuntimeConfigContext";
import { expectNoA11yViolations } from "@/test/a11y";
import { resetFeatures, setFeatureUnavailable } from "@/test/runtimeCapabilities";

import { AgentIntegrationPanel } from "../AgentIntegrationPanel";
import {
  buildPiPrompt,
  buildVerifyPrompt,
  isRemoteHttpsOrigin,
  MCP_AGENTS,
  resolveEndpoints,
  type AgentConnection,
} from "../agentIntegrationPrompts";

const mocks = vi.hoisted(() => ({
  access: vi.fn(),
  link: vi.fn(),
  unlink: vi.fn(),
  copyText: vi.fn(),
  error: vi.fn(),
  project: { projectId: "proj-1" as string | null },
}));
vi.mock("@/client/auth/auth", () => ({
  useGetMcpAccess: mocks.access,
  linkMcpAccess: mocks.link,
  unlinkMcpAccess: mocks.unlink,
}));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ username: "alice" }) }));
// AgentFeedbackSettings.test.tsx covers this section.
vi.mock("../AgentFeedbackSettings", () => ({
  AgentFeedbackSettings: () => <h2>Agent feedback</h2>,
}));
vi.mock("@/lib/utils/clipboard", () => ({ copyText: mocks.copyText }));
vi.mock("@/lib/api/baseUrl", () => ({ API_BASE_URL: "/api" }));
vi.mock("@/contexts/ProjectContext", () => ({ useProject: () => mocks.project }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({ error: mocks.error }) }));
vi.mock(
  "@/contexts/RuntimeCapabilitiesContext",
  async () => (await import("@/test/runtimeCapabilities")).runtimeCapabilitiesMocks,
);

const STANDARD: AgentConnection = {
  apiUrl: "https://qdash.example.com/api",
  mcpUrl: "https://qdash.example.com/mcp",
  projectId: "proj-1",
  mode: "standard",
};
const CLOUDFLARE: AgentConnection = { ...STANDARD, mode: "cloudflare" };

function renderPanel() {
  const onOpenApiTokenTab = vi.fn();
  return {
    onOpenApiTokenTab,
    ...render(<AgentIntegrationPanel onOpenApiTokenTab={onOpenApiTokenTab} />),
  };
}

function promptOf(agent: string) {
  return screen.getByRole("region", { name: `Setup prompt for ${agent}` }).textContent ?? "";
}

function stubOrigin(origin: string) {
  vi.spyOn(window.location, "origin", "get").mockReturnValue(origin);
}

beforeEach(() => {
  vi.stubEnv("VITE_ENV", "");
  mocks.access.mockReturnValue({});
  mocks.project.projectId = "proj-1";
  mocks.copyText.mockResolvedValue(undefined);
  stubOrigin("https://qdash.example.com");
});

afterEach(() => {
  cleanup();
  resetFeatures();
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

const UNLINKED = {
  host: "mcp.example.org",
  email: "member@example.org",
  linked: false,
  matches: false,
  confirmation_id: "reviewed-account",
};
const LINKED = { ...UNLINKED, linked: true, matches: true };
/** Linked earlier, but this browser session carries no verified Cloudflare email. */
const LINKED_WITHOUT_EMAIL = { host: "mcp.example.org", linked: true, matches: false };

function mockAccess(status: object) {
  const refetch = vi.fn();
  mocks.access.mockReturnValue({ data: { data: status }, refetch });
  return refetch;
}

function selectTab(name: string) {
  fireEvent.click(screen.getByRole("tab", { name }));
}

const SIGN_IN_CLIENTS = [
  {
    label: "Codex",
    noun: "command",
    setup: "codex mcp add qdash-lobster-proj-1 --url https://mcp.example.org/mcp/proj-1",
    instruction:
      "Run the command in a terminal and approve browser sign-in if prompted. In the Codex app, open Settings → MCP Servers and select Authenticate for this QDash server if shown.",
  },
  {
    label: "Claude Code",
    noun: "command",
    setup:
      "claude mcp add --transport http qdash-lobster-proj-1 https://mcp.example.org/mcp/proj-1",
    instruction: "Run in a terminal, then run /mcp in Claude Code to sign in with your browser.",
  },
  {
    label: "OpenCode",
    noun: "command",
    setup: "opencode mcp add qdash-lobster-proj-1 --url https://mcp.example.org/mcp/proj-1",
    instruction: "Run in a terminal, then run opencode mcp auth to sign in with your browser.",
  },
  {
    label: "Antigravity",
    noun: "command",
    setup: "agy mcp add --type http qdash-lobster-proj-1 https://mcp.example.org/mcp/proj-1",
    instruction:
      "Run in a terminal and approve browser sign-in when Antigravity connects to this server.",
  },
  {
    label: "Other MCP",
    noun: "URL",
    setup: "https://mcp.example.org/mcp/proj-1",
    instruction: "Use this Streamable HTTP URL in any MCP client that supports OAuth.",
  },
];

describe("browser sign-in", () => {
  function renderCard() {
    const view = renderPanel();
    const card = within(screen.getByRole("region", { name: "Connect with browser sign-in" }));
    return { ...view, card };
  }

  beforeEach(() => vi.stubEnv("VITE_ENV", "Lobster"));

  it.each(SIGN_IN_CLIENTS)(
    "links the reviewed account and copies the $noun for $label",
    async ({ label, noun, setup, instruction }) => {
      const refetch = mockAccess(UNLINKED);
      mocks.link.mockResolvedValue({ data: LINKED });
      const { card, container } = renderCard();
      expect(card.getByRole("tab", { selected: true })).toHaveTextContent("Codex");
      fireEvent.click(card.getByRole("tab", { name: label }));

      const panel = card.getByRole("tabpanel", { name: label });
      expect(panel).toHaveTextContent(instruction);
      expect(within(panel).getByText(setup)).toBeInTheDocument();
      expect(card.queryByText("Linked")).toBeNull();
      expect(card.queryByRole("heading", { name: "Connect another client" })).toBeNull();
      expect(mocks.link).not.toHaveBeenCalled();
      fireEvent.click(card.getByRole("button", { name: `Link account and copy ${noun}` }));

      expect(await card.findByRole("button", { name: "Copied!" })).toBeInTheDocument();
      expect(mocks.copyText).toHaveBeenCalledExactlyOnceWith(setup);
      expect(mocks.link).toHaveBeenCalledExactlyOnceWith({
        expected_confirmation_id: "reviewed-account",
      });
      await waitFor(() => expect(refetch).toHaveBeenCalledOnce());
      await expectNoA11yViolations(container);
    },
  );

  it.each(SIGN_IN_CLIENTS)(
    "copies the $noun for $label without linking a linked account again",
    async ({ label, noun, setup }) => {
      mockAccess(LINKED);
      const { card, container } = renderCard();
      expect(card.getByText("Linked")).toHaveClass("badge-success");
      expect(card.getByRole("heading", { name: "Connect another client" })).toBeInTheDocument();
      expect(card.getByText("member@example.org")).toBeInTheDocument();
      expect(card.getByText("alice")).toBeInTheDocument();
      fireEvent.click(card.getByRole("tab", { name: label }));
      fireEvent.click(card.getByRole("button", { name: `Copy ${noun}` }));

      await waitFor(() => expect(mocks.copyText).toHaveBeenCalledExactlyOnceWith(setup));
      expect(mocks.link).not.toHaveBeenCalled();
      await expectNoA11yViolations(container);
    },
  );

  it("suggests a server name only where no command sets it", () => {
    mockAccess(LINKED);
    const { card } = renderCard();
    expect(card.queryByText(/Suggested server name/)).toBeNull();
    fireEvent.click(card.getByRole("tab", { name: "Other MCP" }));
    expect(card.getByText(/Suggested server name/)).toHaveTextContent("qdash-lobster-proj-1");
  });

  it.each(SIGN_IN_CLIENTS)(
    "shows why a changed account was not linked for $label and reloads the status",
    async ({ label, noun }) => {
      const refetch = mockAccess(UNLINKED);
      const detail =
        "Your Cloudflare sign-in changed. Reload the page and confirm the account to link.";
      mocks.link.mockRejectedValue({ response: { status: 409, data: { detail } } });
      const { card } = renderCard();
      fireEvent.click(card.getByRole("tab", { name: label }));
      fireEvent.click(card.getByRole("button", { name: `Link account and copy ${noun}` }));

      expect(await card.findByRole("alert")).toHaveTextContent(detail);
      await waitFor(() => expect(refetch).toHaveBeenCalledOnce());
      expect(mocks.copyText).not.toHaveBeenCalled();
    },
  );

  it("does not copy when the linked account does not match", async () => {
    mockAccess(UNLINKED);
    mocks.link.mockResolvedValue({ data: { ...LINKED, matches: false } });
    const { card } = renderCard();
    fireEvent.click(card.getByRole("button", { name: "Link account and copy command" }));
    expect(await card.findByRole("alert")).toHaveTextContent("Could not link this account");
    expect(mocks.copyText).not.toHaveBeenCalled();
  });

  it("asks for a manual copy when the clipboard fails", async () => {
    mockAccess(LINKED);
    mocks.copyText.mockRejectedValue(new Error("denied"));
    const { card } = renderCard();
    fireEvent.click(card.getByRole("button", { name: "Copy command" }));
    expect(await card.findByRole("alert")).toHaveTextContent(
      "Could not copy. Select the text above and copy it manually.",
    );
    expect(card.queryByRole("button", { name: "Copied!" })).toBeNull();
  });

  it("reports the new link when only the copy after it fails", async () => {
    mockAccess(UNLINKED);
    mocks.link.mockResolvedValue({ data: LINKED });
    mocks.copyText.mockRejectedValue(new Error("denied"));
    const { card } = renderCard();
    fireEvent.click(card.getByRole("button", { name: "Link account and copy command" }));
    expect(await card.findByRole("alert")).toHaveTextContent(
      "Account linked, but copying failed. Select the text above and copy it manually.",
    );
  });

  it("drops the copied feedback when the client changes", async () => {
    mockAccess(LINKED);
    const { card } = renderCard();
    fireEvent.click(card.getByRole("button", { name: "Copy command" }));
    await card.findByRole("button", { name: "Copied!" });

    fireEvent.click(card.getByRole("tab", { name: "Claude Code" }));
    expect(card.getByRole("button", { name: "Copy command" })).toBeInTheDocument();
    fireEvent.click(card.getByRole("tab", { name: "Codex" }));
    expect(card.getByRole("button", { name: "Copy command" })).toBeInTheDocument();
  });

  it("does not report another client's text as copied after a switch during linking", async () => {
    const refetch = mockAccess(UNLINKED);
    let finishLink = (_: { data: typeof LINKED }) => {};
    mocks.link.mockReturnValue(new Promise((resolve) => (finishLink = resolve)));
    const { card } = renderCard();
    fireEvent.click(card.getByRole("button", { name: "Link account and copy command" }));
    fireEvent.click(card.getByRole("tab", { name: "Other MCP" }));
    finishLink({ data: LINKED });

    await waitFor(() => expect(refetch).toHaveBeenCalledOnce());
    expect(mocks.copyText).toHaveBeenCalledWith(SIGN_IN_CLIENTS[0].setup);
    expect(card.queryByRole("button", { name: "Copied!" })).toBeNull();
  });

  it("names a server after the whole project ID", () => {
    vi.stubEnv("VITE_ENV", "");
    mockAccess(LINKED);
    const projects = [
      "shared-prefix-a",
      "shared-prefix-b",
      "team.a",
      "team:a",
      "team_a",
      "team-a",
      "team_2ea",
    ];
    const names = projects.map((projectId) => {
      mocks.project.projectId = projectId;
      const { card, unmount } = renderCard();
      const codex = card.getByText(/^codex mcp add/).textContent ?? "";
      fireEvent.click(card.getByRole("tab", { name: "Claude Code" }));
      const claude = card.getByText(/^claude mcp add/).textContent ?? "";
      unmount();
      const name = codex.split(" ")[3];
      const url = `https://mcp.example.org/mcp/${projectId}`;
      expect(codex).toBe(`codex mcp add ${name} --url ${url}`);
      expect(claude).toBe(`claude mcp add --transport http ${name} ${url}`);
      return name;
    });
    expect(names[0]).toBe("qdash-mcp-example-org-shared-prefix-a");
    expect(new Set(names).size).toBe(names.length);
    for (const name of names) expect(name).toMatch(/^[A-Za-z0-9_-]+$/);
  });

  it.each([
    ["host with a shell separator", { ...LINKED, host: "bad;host.example" }, "proj-1"],
    ["host with a leading hyphen", { ...LINKED, host: "-bad.example.org" }, "proj-1"],
    ["host with a trailing hyphen", { ...LINKED, host: "bad-.example.org" }, "proj-1"],
    ["host with a numeric last label", { ...LINKED, host: "mcp.example.123" }, "proj-1"],
    ["host with a long label", { ...LINKED, host: `${"a".repeat(64)}.example.org` }, "proj-1"],
    ["project", LINKED, "proj 1; id"],
    ["missing project", LINKED, null],
  ])("offers nothing to copy for an invalid %s", (_, status, projectId) => {
    mockAccess(status);
    mocks.project.projectId = projectId;
    // The name comes from ENV when it is set, and from the host otherwise.
    for (const env of ["Lobster", ""]) {
      vi.stubEnv("VITE_ENV", env);
      const { card, unmount } = renderCard();
      expect(card.getByText("Select a project to get the connection command.")).toBeInTheDocument();
      expect(card.queryByRole("tablist")).toBeNull();
      expect(card.queryByRole("heading", { name: "Connect another client" })).toBeNull();
      expect(card.queryByRole("button", { name: /Copy/ })).toBeNull();
      unmount();
    }
  });

  it("disconnects a linked account", async () => {
    const refetch = mockAccess(LINKED);
    const { card } = renderCard();
    fireEvent.click(card.getByRole("button", { name: "Copy command" }));
    await card.findByRole("button", { name: "Copied!" });
    const disconnect = card.getByRole("button", { name: /^Disconnect/ });
    await waitFor(() => expect(disconnect).toBeEnabled());
    refetch.mockClear();

    fireEvent.click(disconnect);
    expect(card.queryByRole("button", { name: "Copied!" })).toBeNull();
    await waitFor(() => expect(refetch).toHaveBeenCalledOnce());
    expect(mocks.unlink).toHaveBeenCalledOnce();
  });

  it("reports a failed disconnect", async () => {
    mockAccess(LINKED);
    mocks.unlink.mockRejectedValueOnce(new Error("offline"));
    const { card } = renderCard();
    fireEvent.click(card.getByRole("button", { name: /^Disconnect/ }));
    expect(await card.findByRole("alert")).toHaveTextContent("Could not disconnect");
  });

  it("never copies for a mismatched identity and supports revocation", async () => {
    const refetch = mockAccess({ ...LINKED, email: "other@example.org", matches: false });
    const { card, container } = renderCard();
    expect(card.getByText(/linked to another Cloudflare identity/)).toBeInTheDocument();
    expect(card.queryByRole("tablist")).toBeNull();
    expect(card.queryByRole("button", { name: /copy/i })).toBeNull();
    await expectNoA11yViolations(container);

    fireEvent.click(card.getByRole("button", { name: /^Disconnect/ }));
    await waitFor(() => expect(refetch).toHaveBeenCalledOnce());
    expect(mocks.unlink).toHaveBeenCalledOnce();
  });

  it("asks for a Cloudflare sign-in when an unlinked account has no email", () => {
    mockAccess({ ...LINKED_WITHOUT_EMAIL, linked: false });
    const { card } = renderCard();
    expect(card.getByText(/Open QDash through Cloudflare Access/)).toBeInTheDocument();
    expect(card.queryByRole("tablist")).toBeNull();
    expect(card.queryByRole("button", { name: /copy/i })).toBeNull();
    expect(card.queryByRole("button", { name: /^Disconnect/ })).toBeNull();
  });

  it.each(SIGN_IN_CLIENTS)(
    "copies the $noun for $label for a linked account without an email",
    async ({ label, noun, setup }) => {
      mockAccess(LINKED_WITHOUT_EMAIL);
      const { card, container } = renderCard();
      expect(card.getByText("Linked")).toHaveClass("badge-success");
      expect(card.getByText("alice").closest("p")).toHaveTextContent(
        "QDash account alice is already linked to a Cloudflare account.",
      );
      expect(card.queryByText(/Open QDash through Cloudflare Access/)).toBeNull();
      expect(card.getByRole("button", { name: /^Disconnect/ })).toBeInTheDocument();
      expect(card.getByRole("heading", { name: "Connect another client" })).toBeInTheDocument();
      expect(card.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(
        SIGN_IN_CLIENTS.map((client) => client.label),
      );

      fireEvent.click(card.getByRole("tab", { name: label }));
      expect(card.getByText(setup)).toBeInTheDocument();
      fireEvent.click(card.getByRole("button", { name: `Copy ${noun}` }));

      expect(await card.findByRole("button", { name: "Copied!" })).toBeInTheDocument();
      expect(mocks.copyText).toHaveBeenCalledExactlyOnceWith(setup);
      expect(mocks.link).not.toHaveBeenCalled();
      await expectNoA11yViolations(container);
    },
  );

  it("folds the manual setup below the card", async () => {
    mockAccess(LINKED);
    const { container } = renderCard();
    const summary = screen.getByText("Manual setup & other clients");
    expect(summary.closest("details")).not.toHaveAttribute("open");
    fireEvent.click(summary);
    expect(screen.getByRole("region", { name: "Manual setup" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Agent Integration" })).toBeNull();
    expect(screen.getByRole("heading", { name: "Agent feedback" })).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it("reports a failed status check with a retry instead of hiding browser sign-in", async () => {
    const refetch = vi.fn();
    mocks.access.mockReturnValue({ isError: true, refetch });
    const { container } = renderPanel();
    expect(screen.getByRole("alert")).toHaveTextContent(/Could not check whether browser sign-in/);
    expect(screen.getByRole("heading", { name: "Agent Integration" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(refetch).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);
  });

  it("keeps the manual setup choices while the status is checked again", () => {
    mocks.access.mockReturnValue({ isError: true, refetch: vi.fn() });
    const { rerender } = renderPanel();
    selectTab("OpenCode");
    fireEvent.change(screen.getByLabelText("Project ID"), { target: { value: "proj-9" } });
    fireEvent.change(screen.getByLabelText("Environment name"), { target: { value: "lab-two" } });

    mocks.access.mockReturnValue({ isLoading: true });
    rerender(<AgentIntegrationPanel onOpenApiTokenTab={vi.fn()} />);
    expect(screen.getByRole("status")).toHaveTextContent("Checking connection options");
    expect(screen.queryByRole("tablist")).toBeNull();

    mocks.access.mockReturnValue({});
    rerender(<AgentIntegrationPanel onOpenApiTokenTab={vi.fn()} />);
    expect(screen.getByRole("tab", { selected: true })).toHaveTextContent("OpenCode");
    expect(screen.getByLabelText("Project ID")).toHaveValue("proj-9");
    expect(screen.getByLabelText("Environment name")).toHaveValue("lab-two");
  });

  it("shows no error when browser sign-in is not configured", () => {
    mockAccess({ linked: false, matches: false });
    renderPanel();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Connect with browser sign-in" })).toBeNull();
  });
});

describe("manual setup", () => {
  const ENVIRONMENT = "qdash-example-com";

  it("recommends Pi first with a prompt for this QDash", async () => {
    const { container } = renderPanel();

    expect(
      screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent),
    ).toEqual(["Agent Integration", "Agent feedback"]);
    expect(screen.getByRole("tab", { selected: true })).toHaveTextContent("Pi");
    expect(screen.getByText("Recommended")).toHaveClass("badge-primary");
    expect(promptOf("Pi")).toBe(buildPiPrompt(STANDARD));
    expect(screen.getByRole("link", { name: "Pi CLI guide" })).toHaveAttribute(
      "href",
      "https://oqtopus-team.github.io/qdash/user-guide/pi-cli/",
    );
    expect(screen.queryByLabelText("Environment name")).toBeNull();
    expect(screen.queryByLabelText("MCP endpoint")).toBeNull();
    expect(screen.queryByText("Verify connection after restart")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("shows one client at a time in a single panel", async () => {
    const { container } = renderPanel();
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
      "Pi",
      "Codex",
      "Claude Code",
      "OpenCode",
      "Antigravity",
      "Claude Desktop",
    ]);

    for (const agent of MCP_AGENTS) {
      selectTab(agent.label);

      const tab = screen.getByRole("tab", { selected: true });
      expect(tab).toHaveTextContent(agent.label);
      const panel = screen.getByRole("tabpanel", { name: agent.label });
      expect(tab).toHaveAttribute("aria-controls", panel.id);
      expect(panel).toHaveTextContent(`${agent.transport} · ${agent.configPath}`);
      expect(panel).toHaveTextContent(agent.note);
      expect(screen.getAllByRole("region", { name: /^Setup prompt for/ })).toHaveLength(1);
      expect(promptOf(agent.label)).toBe(
        agent.buildPrompt({ ...STANDARD, environment: ENVIRONMENT }),
      );
      expect(screen.queryAllByRole("button", { name: /Copy TOML/ })).toHaveLength(
        agent.id === "codex" ? 1 : 0,
      );
      await expectNoA11yViolations(container);
    }

    selectTab("Pi");
    expect(promptOf("Pi")).toBe(buildPiPrompt(STANDARD));
  });

  it("opens the API Token tab and links to the docs", () => {
    const { onOpenApiTokenTab } = renderPanel();

    fireEvent.click(screen.getByRole("button", { name: "Get API token" }));
    expect(onOpenApiTokenTab).toHaveBeenCalledOnce();
    expect(screen.getByRole("link", { name: "Documentation" })).toHaveAttribute(
      "href",
      "https://oqtopus-team.github.io/qdash/user-guide/agent-integration/",
    );
  });

  it("follows the project while it loads, then keeps the user's edit", () => {
    mocks.project.projectId = null;
    const { rerender } = renderPanel();
    const input = screen.getByLabelText("Project ID");
    expect(input).toHaveValue("");

    mocks.project.projectId = "proj-2";
    rerender(<AgentIntegrationPanel onOpenApiTokenTab={vi.fn()} />);
    expect(input).toHaveValue("proj-2");
    expect(promptOf("Pi")).toContain('project_id = "proj-2"');

    fireEvent.change(input, { target: { value: "" } });
    expect(input).toHaveValue("");
    expect(promptOf("Pi")).not.toContain("project_id");
    selectTab("Codex");
    expect(screen.getByLabelText("Project ID")).toHaveValue("");
    expect(promptOf("Codex")).not.toContain("X-Project-Id");
  });

  it("copies the endpoint when Remote MCP is available", async () => {
    renderPanel();
    selectTab("Codex");

    expect(screen.getByLabelText("MCP endpoint")).toHaveValue("https://qdash.example.com/mcp");
    const copy = screen.getByRole("button", { name: "Copy MCP endpoint" });
    fireEvent.click(copy);
    await waitFor(() => expect(copy).toHaveTextContent("Copied!"));
    expect(mocks.copyText).toHaveBeenCalledWith("https://qdash.example.com/mcp");
  });

  it("explains an unavailable Remote MCP and keeps the prompts", async () => {
    setFeatureUnavailable("mcp", "MCP is disabled here.");
    const { container } = renderPanel();
    expect(screen.queryByText("Remote MCP is not available")).toBeNull();
    selectTab("Codex");

    expect(screen.getByText("Remote MCP is not available")).toBeInTheDocument();
    expect(screen.getByText("MCP is disabled here.")).toBeInTheDocument();
    expect(screen.queryByLabelText("MCP endpoint")).toBeNull();
    expect(promptOf("Codex")).toContain("https://qdash.example.com/mcp");
    await expectNoA11yViolations(container);
  });

  it.each([
    ["Lab_02", "lab-02"],
    ["___", "lobster"],
  ])("prefers a usable runtime ENV (%s) over the host", (env, expected) => {
    stubOrigin("https://lobster-qdash.example.com");
    render(
      <RuntimeConfigProvider
        value={{ env, defaultTheme: "light", apiUrl: "/api", timezone: "Asia/Tokyo" }}
      >
        <AgentIntegrationPanel onOpenApiTokenTab={vi.fn()} />
      </RuntimeConfigProvider>,
    );
    selectTab("Codex");
    const field = screen.getByLabelText("Environment name");
    expect(field).toHaveValue(expected);
    expect(field).toHaveAccessibleDescription(
      /Choose a distinct name for each instance and project\.$/,
    );
    expect(field.nextElementSibling).toHaveTextContent(
      `Server qdash-${expected}. Choose a distinct name for each instance and project.`,
    );
    expect(promptOf("Codex")).toContain(`[mcp_servers.qdash-${expected}]`);
    fireEvent.change(field, { target: { value: "another-lab" } });
    expect(promptOf("Codex")).toContain("QDASH_ANOTHER_LAB_API_TOKEN");
  });

  it("scopes credentials, copied TOML and verification to the selected instance", async () => {
    stubOrigin("https://lobster-qdash.example.com");
    const { container } = renderPanel();
    selectTab("Codex");
    const field = screen.getByLabelText("Environment name");
    expect(field).toHaveValue("lobster");
    fireEvent.click(screen.getByRole("button", { name: "Cloudflare Access" }));
    expect(screen.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "QDASH_LOBSTER_API_TOKEN",
      "QDASH_LOBSTER_CF_ACCESS_CLIENT_ID",
      "QDASH_LOBSTER_CF_ACCESS_CLIENT_SECRET",
    ]);
    const setup = promptOf("Codex");
    expect(setup).toContain("If any setting differs, stop");
    fireEvent.click(screen.getByRole("button", { name: /Copy TOML/ }));
    await waitFor(() =>
      expect(mocks.copyText).toHaveBeenCalledWith(
        expect.stringContaining("[mcp_servers.qdash-lobster]"),
      ),
    );
    expect(setup).toContain(mocks.copyText.mock.calls[0]?.[0]);

    fireEvent.change(field, { target: { value: "bad]name" } });
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(field).toHaveAccessibleDescription(/lowercase letters and digits/);
    expect(screen.queryByRole("button", { name: /Copy TOML/ })).toBeNull();
    expect(screen.queryByRole("region", { name: /^Setup prompt/ })).toBeNull();
    expect(screen.queryByText("Verify connection after restart")).toBeNull();
    await expectNoA11yViolations(container);

    fireEvent.change(field, { target: { value: "lab-two" } });
    const verify = screen.getByRole("region", { name: /Verification prompt for connection check/ });
    expect(verify).toHaveTextContent("qdash-lab-two");
    expect(verify).toHaveTextContent("qdash://environment");
    expect(verify).toHaveTextContent("proj-1");
    expect(promptOf("Codex")).toContain("QDASH_LAB_TWO_API_TOKEN");
  });

  it("keeps ports separate and suppresses prompts for invalid project IDs", () => {
    stubOrigin("http://localhost:5714");
    renderPanel();
    selectTab("Codex");
    expect(promptOf("Codex")).toContain("qdash-localhost-5714");
    const commands = screen.getByText(/IFS= read -r -s/);
    expect(commands).toHaveTextContent("QDASH_LOCALHOST_5714_API_TOKEN");
    expect(commands.closest("details")).not.toHaveAttribute("open");

    const project = screen.getByLabelText("Project ID");
    fireEvent.change(project, { target: { value: "invalid id" } });
    expect(project).toHaveAttribute("aria-invalid", "true");
    expect(screen.queryByRole("button", { name: /Copy (TOML|prompt)/ })).toBeNull();
    selectTab("Pi");
    expect(screen.queryByRole("button", { name: /Copy prompt/ })).toBeNull();
  });

  it("asks for an administrator's service token in Cloudflare Access mode", async () => {
    const { container } = renderPanel();
    expect(screen.getByRole("note")).toHaveTextContent(/switch to Cloudflare Access/);
    expect(promptOf("Pi")).not.toContain("CF_ACCESS");

    const toggle = screen.getByRole("button", { name: "Cloudflare Access" });
    fireEvent.click(toggle);

    expect(toggle).toHaveAttribute("aria-pressed", "true");
    const note = screen.getByRole("note");
    expect(note).toHaveTextContent(/Ask your QDash administrator for a Cloudflare Access service/);
    expect(note).toHaveTextContent(/CF-Access-Client-Id and CF-Access-Client-Secret/);
    expect(promptOf("Pi")).toBe(buildPiPrompt(CLOUDFLARE));
    selectTab("Codex");
    expect(promptOf("Codex")).toBe(
      MCP_AGENTS[0].buildPrompt({ ...CLOUDFLARE, environment: ENVIRONMENT }),
    );
    await expectNoA11yViolations(container);
  });

  it("does not suggest Cloudflare Access on a local QDash", () => {
    stubOrigin("http://localhost:5714");
    renderPanel();

    expect(screen.queryByRole("note")).toBeNull();
  });

  it("copies the shown prompt and drops the confirmation when the client changes", async () => {
    renderPanel();
    selectTab("Codex");
    const copy = screen.getByRole("button", { name: "Copy prompt for Codex" });
    fireEvent.click(copy);

    await waitFor(() => expect(copy).toHaveTextContent("Copied!"));
    expect(mocks.copyText).toHaveBeenCalledWith(
      MCP_AGENTS[0].buildPrompt({ ...STANDARD, environment: ENVIRONMENT }),
    );

    selectTab("OpenCode");
    expect(screen.getByRole("button", { name: "Copy prompt for OpenCode" })).toHaveTextContent(
      "Copy prompt",
    );
  });

  it.each(["Copy MCP endpoint", "Copy TOML for Codex", "Copy prompt for Codex"])(
    "names the button after its visible text once %s is done",
    async (name) => {
      const { container } = renderPanel();
      selectTab("Codex");
      fireEvent.click(screen.getByRole("button", { name }));

      const copied = await screen.findByRole("button", { name: `Copied! — ${name}` });
      expect(copied).toHaveTextContent("Copied!");
      await expectNoA11yViolations(container);
    },
  );

  it("folds a read-only verification prompt below the setup prompt", async () => {
    const { container } = renderPanel();
    selectTab("Claude Code");
    const summary = screen.getByText("Verify connection after restart");
    const details = summary.closest("details");
    expect(details).not.toHaveAttribute("open");
    fireEvent.click(summary);
    expect(details).toHaveAttribute("open");

    const prompt = buildVerifyPrompt({ ...STANDARD, environment: ENVIRONMENT });
    expect(
      screen.getByRole("region", { name: "Verification prompt for connection check" }).textContent,
    ).toBe(prompt);
    expect(prompt).toContain("qdash_list_chips");
    expect(prompt).toContain("qdash://skills/qdash");
    expect(prompt).toMatch(/make no writes/);
    expect(prompt).toMatch(/print no tokens or secrets/);

    const copy = screen.getByRole("button", { name: "Copy prompt for connection check" });
    fireEvent.click(copy);
    await waitFor(() => expect(copy).toHaveTextContent("Copied!"));
    expect(mocks.copyText).toHaveBeenCalledWith(prompt);
    await expectNoA11yViolations(container);
  });

  it("reports a failed copy", async () => {
    mocks.copyText.mockRejectedValue(new Error("denied"));
    renderPanel();
    const copy = screen.getByRole("button", { name: "Copy prompt for Pi" });
    fireEvent.click(copy);

    await waitFor(() => expect(mocks.error).toHaveBeenCalledOnce());
    expect(copy).toHaveTextContent("Copy prompt");
  });
});

describe("agent setup prompts", () => {
  const prompts = [
    { id: "pi", buildPrompt: buildPiPrompt },
    ...MCP_AGENTS.map(({ id, buildPrompt }) => ({ id, buildPrompt })),
  ];

  it.each(prompts)(
    "$id keeps secrets out of files and verifies with one read",
    ({ buildPrompt }) => {
      const standard = buildPrompt(STANDARD);
      expect(standard).toContain("proj-1");
      expect(standard).toContain("QDASH_API_TOKEN");
      expect(standard).toMatch(/Never write the value of a token or secret/);
      expect(standard).toMatch(/single read-only qdash_list_chips call/);
      expect(standard).not.toContain("CF_ACCESS");

      const cloudflare = buildPrompt(CLOUDFLARE);
      expect(cloudflare).toContain("CF_ACCESS_CLIENT_ID");
      expect(cloudflare).toContain("CF_ACCESS_CLIENT_SECRET");
      expect(cloudflare).toMatch(/service token from my QDash administrator/);
    },
  );

  it.each(MCP_AGENTS)("$id keeps two deployments separate", ({ buildPrompt }) => {
    for (const environment of ["lobster", "crab"]) {
      const prompt = buildPrompt({
        ...CLOUDFLARE,
        environment,
        mcpUrl: `https://${environment}-qdash.example.com/mcp`,
      });
      expect(prompt).toContain(`"qdash-${environment}"`);
      expect(prompt).toContain(`QDASH_${environment.toUpperCase()}_API_TOKEN`);
      expect(prompt).not.toMatch(/\bCF_ACCESS_CLIENT_(ID|SECRET)\b/);
    }
  });

  it.each(MCP_AGENTS)("$id points to the QDash skill", ({ buildPrompt }) => {
    expect(buildPrompt(STANDARD)).toContain("qdash://skills/qdash");
  });

  it("uses each client's own way to read headers from the environment", () => {
    const [codex, claudeCode, openCode] = MCP_AGENTS.map((agent) => agent.buildPrompt(CLOUDFLARE));

    expect(claudeCode).toContain('"Authorization": "Bearer ${QDASH_API_TOKEN}"');
    expect(claudeCode).toContain('"CF-Access-Client-Secret": "${CF_ACCESS_CLIENT_SECRET}"');
    expect(codex).toContain('bearer_token_env_var = "QDASH_API_TOKEN"');
    expect(codex).toContain('http_headers = { "X-Project-Id" = "proj-1" }');
    expect(codex).toContain('"CF-Access-Client-Secret" = "CF_ACCESS_CLIENT_SECRET"');
    expect(openCode).toMatch(/"mcp": \{\s+"servers": \{\s+"qdash": \{/);
    expect(openCode).toContain('"type": "remote"');
    expect(openCode).toContain('"oauth": false');
    expect(openCode).toContain('"Authorization": "Bearer {env:QDASH_API_TOKEN}"');
  });

  it("connects Pi and stdio through QDASH_* variables behind Cloudflare Access", () => {
    // config.toml has no way to name a variable for the Access secret.
    for (const build of [buildPiPrompt, MCP_AGENTS[3].buildPrompt, MCP_AGENTS[4].buildPrompt]) {
      expect(build(STANDARD)).toContain('api_token_env = "QDASH_API_TOKEN"');
      expect(build(CLOUDFLARE)).not.toContain("api_token_env");
      expect(build(CLOUDFLARE)).toContain("QDASH_CF_ACCESS_CLIENT_SECRET");
      expect(build(CLOUDFLARE)).toContain("QDASH_BASE_URL");
    }
    expect(MCP_AGENTS[4].buildPrompt(STANDARD)).toContain("--profile qdash");
    expect(MCP_AGENTS[4].buildPrompt(CLOUDFLARE)).toContain("--use-env");
  });
});

describe("local stdio prompts", () => {
  it.each([MCP_AGENTS[3], MCP_AGENTS[4]])("$id builds the SDK after installing", (agent) => {
    for (const connection of [STANDARD, CLOUDFLARE]) {
      expect(agent.buildPrompt(connection)).toMatch(/`bun install`, then `bun run build:sdk`/);
    }
  });
});

describe("QDash address helpers", () => {
  it("resolves the API on the page's origin or on its own", () => {
    expect(resolveEndpoints("https://q.example", "/api/")).toEqual({
      apiUrl: "https://q.example/api",
      mcpUrl: "https://q.example/mcp",
    });
    expect(resolveEndpoints("https://q.example", "http://127.0.0.1:5715").apiUrl).toBe(
      "http://127.0.0.1:5715",
    );
  });

  it.each([
    ["https://qdash.example.com", true],
    ["http://qdash.example.com", false],
    ["https://localhost:5714", false],
    ["https://127.0.0.1", false],
    ["https://[::1]:5714", false],
    ["https://lab.local", false],
  ])("reads %s as remote HTTPS: %s", (origin, expected) => {
    expect(isRemoteHttpsOrigin(origin)).toBe(expected);
  });
});
