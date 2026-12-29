import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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

describe("AgentIntegrationPanel", () => {
  it("links the signed-in account and copies a project-scoped command", async () => {
    const status = {
      host: "lobster-qdash.example.org",
      email: "member@example.org",
      linked: false,
      matches: false,
      confirmation_id: "reviewed-account",
    };
    const refetch = vi.fn();
    mocks.access.mockReturnValue({ data: { data: status }, refetch });
    mocks.link.mockResolvedValue({ data: { ...status, linked: true, matches: true } });
    vi.stubEnv("VITE_ENV", "Lobster");
    const { container } = renderPanel();
    expect(screen.getByText(/Codex uses your QDash project permissions/)).toBeInTheDocument();
    expect(mocks.link).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Link account and copy command" }));
    await waitFor(() =>
      expect(mocks.copyText).toHaveBeenCalledWith(
        "codex mcp add qdash-lobster-proj-1 --url https://lobster-qdash.example.org/mcp/proj-1",
      ),
    );
    expect(mocks.link).toHaveBeenCalledExactlyOnceWith({
      expected_confirmation_id: "reviewed-account",
    });
    await expectNoA11yViolations(container);
  });

  it("shows why a changed Cloudflare account was not linked and reloads the status", async () => {
    const refetch = vi.fn();
    mocks.access.mockReturnValue({
      data: {
        data: {
          host: "mcp.example.org",
          email: "member@example.org",
          linked: false,
          matches: false,
          confirmation_id: "reviewed-account",
        },
      },
      refetch,
    });
    const detail =
      "Your Cloudflare sign-in changed. Reload the page and confirm the account to link.";
    mocks.link.mockRejectedValue({ response: { status: 409, data: { detail } } });
    renderPanel();
    fireEvent.click(screen.getByRole("button", { name: "Link account and copy command" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(detail);
    await waitFor(() => expect(refetch).toHaveBeenCalledOnce());
    expect(mocks.copyText).not.toHaveBeenCalled();
  });

  it("names a server after the whole project ID", () => {
    mocks.access.mockReturnValue({
      data: {
        data: {
          host: "mcp.example.org",
          email: "member@example.org",
          linked: true,
          matches: true,
          confirmation_id: "reviewed-account",
        },
      },
      refetch: vi.fn(),
    });
    const names = [
      "shared-prefix-a",
      "shared-prefix-b",
      "team.a",
      "team:a",
      "team_a",
      "team-a",
    ].map((projectId) => {
      mocks.project.projectId = projectId;
      const { unmount } = renderPanel();
      const command = screen.getByText(/^codex mcp add/).textContent ?? "";
      unmount();
      expect(command).toMatch(new RegExp(`/mcp/${projectId}$`));
      return command.split(" ")[3];
    });
    expect(names[0]).toBe("qdash-mcp-example-org-shared-prefix-a");
    expect(new Set(names).size).toBe(names.length);
    for (const name of names) expect(name).toMatch(/^[A-Za-z0-9_-]+$/);
  });

  it("reports a failed status check with a retry instead of hiding browser sign-in", async () => {
    const refetch = vi.fn();
    mocks.access.mockReturnValue({ isError: true, refetch });
    const { container } = renderPanel();
    expect(screen.getByRole("alert")).toHaveTextContent(/Could not check whether browser sign-in/);
    expect(screen.getByRole("heading", { name: "Remote MCP" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(refetch).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);
  });

  it("shows no error when browser sign-in is not configured", () => {
    mocks.access.mockReturnValue({ data: { data: { linked: false, matches: false } } });
    renderPanel();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Connect Codex" })).toBeNull();
  });

  it("never copies a command for a mismatched identity and supports revocation", async () => {
    const refetch = vi.fn();
    mocks.access.mockReturnValue({
      data: {
        data: { host: "mcp.example.org", email: "other@example.org", linked: true, matches: false },
      },
      refetch,
    });
    renderPanel();
    expect(screen.queryByRole("button", { name: "Copy command" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Disconnect Cloudflare/ }));
    await waitFor(() => expect(refetch).toHaveBeenCalledOnce());
    expect(mocks.unlink).toHaveBeenCalledOnce();
  });

  it("recommends Pi first with a prompt for this QDash", async () => {
    const { container } = renderPanel();

    expect(
      screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent),
    ).toEqual(["Agent Integration", "Pi", "Remote MCP", "Verify connection", "Agent feedback"]);
    expect(screen.getByText("Recommended")).toHaveClass("badge-primary");
    expect(promptOf("Pi")).toBe(buildPiPrompt(STANDARD));
    expect(screen.getByRole("link", { name: "Pi CLI guide" })).toHaveAttribute(
      "href",
      "https://oqtopus-team.github.io/qdash/user-guide/pi-cli/",
    );
    await expectNoA11yViolations(container);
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
    expect(promptOf("Codex (CLI & App)")).not.toContain("X-Project-Id");
  });

  it("shows the endpoint when Remote MCP is available", async () => {
    renderPanel();

    expect(screen.getByText("Available")).toHaveClass("badge-success");
    expect(screen.getByLabelText("MCP endpoint")).toHaveValue("https://qdash.example.com/mcp");
    const copy = screen.getByRole("button", { name: "Copy MCP endpoint" });
    fireEvent.click(copy);
    await waitFor(() => expect(copy).toHaveTextContent("Copied!"));
    expect(mocks.copyText).toHaveBeenCalledWith("https://qdash.example.com/mcp");
  });

  it("explains how to register multiple QDash environments", () => {
    renderPanel();

    const card = screen.getByRole("region", { name: "Remote MCP" });
    expect(card).toHaveTextContent(
      /multiple QDash environments.*qdash-prod and qdash-staging.*own token environment variable/,
    );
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
    expect(screen.getByLabelText(/Environment name/)).toHaveValue(expected);
    expect(promptOf("Codex (CLI & App)")).toContain(`[mcp_servers.qdash-${expected}]`);
    fireEvent.change(screen.getByLabelText(/Environment name/), {
      target: { value: "another-lab" },
    });
    expect(promptOf("Codex (CLI & App)")).toContain("QDASH_ANOTHER_LAB_API_TOKEN");
  });

  it("scopes credentials, copied TOML and verification to the selected instance", async () => {
    stubOrigin("https://lobster-qdash.qiqb.dev");
    const { container } = renderPanel();
    const field = screen.getByLabelText(/Environment name/);
    expect(field).toHaveValue("lobster");
    fireEvent.click(screen.getByRole("button", { name: "Cloudflare Access" }));
    const setup = promptOf("Codex (CLI & App)");
    expect(setup).toContain("[mcp_servers.qdash-lobster]");
    expect(setup).toContain("QDASH_LOBSTER_CF_ACCESS_CLIENT_SECRET");
    expect(setup).toContain("QDASH_LOBSTER_CF_ACCESS_CLIENT_ID");
    expect(setup).toContain("QDASH_LOBSTER_API_TOKEN");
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
    expect(screen.queryByRole("button", { name: /Copy TOML/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /connection check/ })).toBeNull();
    fireEvent.change(field, { target: { value: "lab-two" } });
    const verify = screen.getByRole("region", { name: /Verification prompt for connection check/ });
    expect(verify).toHaveTextContent("qdash-lab-two");
    expect(verify).toHaveTextContent("qdash://environment");
    expect(verify).toHaveTextContent("proj-1");
    expect(promptOf("Codex (CLI & App)")).toContain("QDASH_LAB_TWO_API_TOKEN");
    await expectNoA11yViolations(container);
  });

  it("keeps ports separate and suppresses prompts for invalid project IDs", () => {
    stubOrigin("http://localhost:5714");
    renderPanel();
    expect(promptOf("Codex (CLI & App)")).toContain("qdash-localhost-5714");
    expect(screen.getByText(/IFS= read -r -s/)).toHaveTextContent("QDASH_LOCALHOST_5714_API_TOKEN");
    fireEvent.change(screen.getByLabelText("Project ID"), { target: { value: "invalid id" } });
    expect(screen.queryByRole("button", { name: /Copy TOML/ })).toBeNull();
  });

  it("explains an unavailable Remote MCP and keeps the prompts", async () => {
    setFeatureUnavailable("mcp", "MCP is disabled here.");
    const { container } = renderPanel();

    expect(screen.getByText("Remote MCP is not available")).toBeTruthy();
    expect(screen.getByText("MCP is disabled here.")).toBeTruthy();
    expect(screen.queryByText("Available")).toBeNull();
    expect(screen.queryByLabelText("MCP endpoint")).toBeNull();
    expect(promptOf("Codex (CLI & App)")).toContain("https://qdash.example.com/mcp");
    await expectNoA11yViolations(container);
  });

  it("starts on Codex and switches between all agent tabs", async () => {
    const { container } = renderPanel();
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
      "Codex (CLI & App)",
      "Claude Code",
      "OpenCode",
      "Antigravity",
      "Claude Desktop (Local stdio)",
    ]);
    expect(screen.getByRole("tab", { selected: true })).toHaveTextContent("Codex (CLI & App)");

    for (const agent of MCP_AGENTS) {
      const tab = screen.getByRole("tab", { name: agent.label });
      fireEvent.click(tab);

      expect(tab).toHaveAttribute("aria-selected", "true");
      const panel = screen.getByRole("tabpanel", { name: agent.label });
      expect(tab).toHaveAttribute("aria-controls", panel.id);
      expect(panel).toHaveTextContent(agent.configPath);
      expect(promptOf(agent.label)).toBe(
        agent.buildPrompt({ ...STANDARD, environment: "qdash-example-com" }),
      );
      await expectNoA11yViolations(container);
    }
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
    expect(promptOf("Codex (CLI & App)")).toBe(
      MCP_AGENTS[0].buildPrompt({ ...CLOUDFLARE, environment: "qdash-example-com" }),
    );
    await expectNoA11yViolations(container);
  });

  it("does not suggest Cloudflare Access on a local QDash", () => {
    stubOrigin("http://localhost:5714");
    renderPanel();

    expect(screen.queryByRole("note")).toBeNull();
  });

  it("copies the shown prompt and drops the confirmation when the prompt changes", async () => {
    renderPanel();
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt for Codex (CLI & App)" }));

    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Copy prompt for Codex (CLI & App)" }),
      ).toHaveTextContent("Copied!"),
    );
    expect(mocks.copyText).toHaveBeenCalledWith(
      MCP_AGENTS[0].buildPrompt({ ...STANDARD, environment: "qdash-example-com" }),
    );
    expect(screen.getByRole("button", { name: "Copy prompt for Pi" })).toHaveTextContent(
      "Copy prompt",
    );

    fireEvent.click(screen.getByRole("tab", { name: "OpenCode" }));
    expect(screen.getByRole("button", { name: "Copy prompt for OpenCode" })).toHaveTextContent(
      "Copy prompt",
    );
  });

  it("offers a read-only verification prompt", async () => {
    const { container } = renderPanel();
    const prompt = buildVerifyPrompt({ ...STANDARD, environment: "qdash-example-com" });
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
