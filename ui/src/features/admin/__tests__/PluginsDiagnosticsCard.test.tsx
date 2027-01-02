import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { AdminPageContent } from "@/features/admin/AdminPageContent";
import { PluginsDiagnosticsCard } from "@/features/admin/PluginsDiagnosticsCard";
import type { ListPluginsResponse, PluginAgentToolInfo, PluginInfo } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

import { renderAdmin } from "./renderAdmin";

type QueryState = { isLoading: boolean; isError: boolean; isFetching: boolean };

const mocks = vi.hoisted(() => ({
  report: undefined as ListPluginsResponse | undefined,
  tools: [] as PluginAgentToolInfo[] | undefined,
  pluginsState: { isLoading: false, isError: false, isFetching: false } as QueryState,
  toolsState: { isLoading: false, isError: false, isFetching: false } as QueryState,
  refetchPlugins: vi.fn(),
  refetchTools: vi.fn(),
  invalidateQueries: vi.fn(),
}));

vi.mock("@/client/plugins/plugins", () => ({
  useListPlugins: () => ({
    data: mocks.report ? { data: mocks.report } : undefined,
    ...mocks.pluginsState,
    refetch: mocks.refetchPlugins,
  }),
  useListPluginAgentTools: () => ({
    data: mocks.tools ? { data: { tools: mocks.tools } } : undefined,
    ...mocks.toolsState,
    refetch: mocks.refetchTools,
  }),
}));

vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({ user: { username: "root", system_role: "admin" } }),
}));

vi.mock("@/client/auth/auth", () => ({
  useRegisterUser: () => ({ mutateAsync: vi.fn(), isPending: false, error: null }),
}));

vi.mock("@tanstack/react-query", () => ({
  useQueryClient: () => ({ invalidateQueries: mocks.invalidateQueries }),
}));

// PluginHookControls.test.tsx covers the controls themselves.
vi.mock("@/features/admin/PluginHookControls", () => ({
  PluginHookControls: ({ pluginId }: { pluginId: string }) => (
    <p>Delivery controls of {pluginId}</p>
  ),
}));

vi.mock("@/client/admin/admin", () => {
  const idleMutation = () => ({ mutateAsync: vi.fn(), isPending: false, error: null });
  return {
    useListAllUsers: () => ({ data: { data: { users: [], total: 0 } }, isLoading: false }),
    useListAllProjects: () => ({ data: { data: { projects: [], total: 0 } }, isLoading: false }),
    useAddProjectMemberAdmin: idleMutation,
    useRemoveProjectMemberAdmin: idleMutation,
    useUpdateUserSettings: idleMutation,
    useDeleteUser: idleMutation,
    useCreateProjectForUser: idleMutation,
    useBulkImportUsers: idleMutation,
    useAdminDeleteProject: idleMutation,
    getListAllUsersQueryKey: () => ["admin-users"],
    getListAllProjectsQueryKey: () => ["admin-projects"],
    getListAdminPluginHooksQueryKey: () => ["admin-plugin-hooks"],
  };
});

function plugin(overrides: Partial<PluginInfo>): PluginInfo {
  return {
    id: "qdash-qubex",
    name: "Qubex",
    version: "1.2.0",
    required_sdk_api_version: "1.0.0",
    distribution_version: "1.2.0",
    origin: "qdash_qubex:plugin",
    status: "enabled",
    compatibility_status: "compatible",
    backends: [],
    tasks: [],
    target_planners: [],
    scheduling_policies: [],
    hooks: [],
    before_hooks: [],
    routes: [],
    agent_tools: [],
    exporters: [],
    knowledge: [],
    topologies: [],
    capabilities: {},
    missing_dependencies: [],
    warnings: [],
    ...overrides,
  };
}

const getStatusTool: PluginAgentToolInfo = {
  plugin_id: "qdash-qubex",
  name: "get_status",
  description: "Read the backend status",
  input_schema: { type: "object", properties: { chip_id: { type: "string" } } },
  read_only: true,
};

function report(overrides: Partial<ListPluginsResponse> = {}): ListPluginsResponse {
  return {
    installed_sdk_api_version: "1.0.0",
    ok: true,
    config: {
      default_backend: "qubex",
      configured_backends: ["qubex"],
      backend_work_pools: { qubex: "user-flows-pool" },
      default_work_pool: "user-flows-pool",
      load_error: null,
    },
    plugins: [],
    issues: [],
    ...overrides,
  };
}

function section(name: string | RegExp): HTMLElement {
  return screen.getByRole("region", { name });
}

/** Expands a plugin row and returns its list item. */
function expandPlugin(name: string): HTMLElement {
  const toggle = screen.getByRole("button", { name });
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(toggle);
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  return pluginItem(name);
}

function pluginItem(name: string): HTMLElement {
  const item = screen.getByRole("heading", { name }).closest("li");
  if (!item) throw new Error(`no plugin item for ${name}`);
  return item;
}

/** Text of the detail row with this label, or null when it is not shown. */
function detail(item: HTMLElement, label: string): string | null {
  const term = within(item)
    .queryAllByRole("term")
    .find((element) => element.textContent === label);
  return term?.nextElementSibling?.textContent ?? null;
}

describe("PluginsDiagnosticsCard", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    mocks.report = undefined;
    mocks.tools = [];
    mocks.pluginsState = { isLoading: false, isError: false, isFetching: false };
    mocks.toolsState = { isLoading: false, isError: false, isFetching: false };
  });

  it("shows a loader while the diagnostics load", async () => {
    mocks.pluginsState = { isLoading: true, isError: false, isFetching: true };
    mocks.toolsState = { isLoading: true, isError: false, isFetching: true };
    render(<PluginsDiagnosticsCard />);

    expect(screen.getByLabelText("Loading plugins")).toBeTruthy();
    expect(screen.getByLabelText("Loading agent tools")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Refresh" }).hasAttribute("disabled")).toBe(true);
    await expectNoA11yViolations();
  });

  it("reports a failed load inline", async () => {
    mocks.tools = undefined;
    mocks.pluginsState = { isLoading: false, isError: true, isFetching: false };
    mocks.toolsState = { isLoading: false, isError: true, isFetching: false };
    render(<PluginsDiagnosticsCard />);

    const alerts = screen.getAllByRole("alert");
    expect(alerts.map((alert) => alert.textContent)).toEqual([
      "Failed to load plugin diagnostics",
      "Failed to load plugin agent tools",
    ]);
    await expectNoA11yViolations();
  });

  it("reports a failed plugins load while the agent tools still show", () => {
    mocks.tools = [getStatusTool];
    mocks.pluginsState = { isLoading: false, isError: true, isFetching: false };
    render(<PluginsDiagnosticsCard />);

    expect(screen.getByRole("alert").textContent).toBe("Failed to load plugin diagnostics");
    expect(screen.queryByText("Healthy")).toBeNull();
    expect(screen.getByText("get_status")).toBeTruthy();
  });

  it("keeps the last plugin diagnostics when a refresh fails", async () => {
    mocks.report = report({
      ok: false,
      plugins: [plugin({})],
      issues: [{ severity: "error", code: "load-failed", message: "Import failed" }],
    });
    mocks.pluginsState = { isLoading: false, isError: true, isFetching: false };
    render(<PluginsDiagnosticsCard />);

    expect(screen.getByRole("alert").textContent).toBe(
      "Failed to refresh plugin diagnostics; showing the last loaded results",
    );
    expect(screen.getByRole("heading", { name: "Qubex" })).toBeTruthy();
    expect(screen.getByText("Import failed")).toBeTruthy();
    expect(screen.getByText("Issues found (1 error)")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("reports a failed agent tools load while the plugins still show", () => {
    mocks.report = report({ plugins: [plugin({})] });
    mocks.tools = undefined;
    mocks.toolsState = { isLoading: false, isError: true, isFetching: false };
    render(<PluginsDiagnosticsCard />);

    expect(screen.getByRole("alert").textContent).toBe("Failed to load plugin agent tools");
    expect(screen.getByRole("heading", { name: "Qubex" })).toBeTruthy();
    expect(screen.queryByText("No plugin agent tools")).toBeNull();
  });

  it("keeps the last agent tools when a refresh fails", async () => {
    mocks.report = report();
    mocks.tools = [getStatusTool];
    mocks.toolsState = { isLoading: false, isError: true, isFetching: false };
    render(<PluginsDiagnosticsCard />);

    expect(screen.getByRole("alert").textContent).toBe(
      "Failed to refresh plugin agent tools; showing the last loaded tools",
    );
    expect(screen.getByText("get_status")).toBeTruthy();
    expect(screen.getByText("Read-only")).toBeTruthy();
    expect(screen.getByText("Healthy")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("shows a healthy empty setup", async () => {
    mocks.report = report({ installed_sdk_api_version: "2.0.0" });
    render(<PluginsDiagnosticsCard />);

    expect(screen.getByText("Healthy")).toBeTruthy();
    expect(screen.getByText("0 plugins · 1 backend · 0 agent tools · SDK API 2.0.0")).toBeTruthy();
    expect(screen.getByText("No plugins installed")).toBeTruthy();
    expect(screen.getByText("No plugin agent tools")).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Diagnostics" })).toBeNull();
    await expectNoA11yViolations();
  });

  it("summarizes each plugin on a collapsed row", async () => {
    mocks.report = report({
      plugins: [
        plugin({
          backends: ["qubex"],
          tasks: ["qubex", "fake"],
          capabilities: { qubex: ["FluxTuning", "FastReset"] },
          topologies: ["heavy-hex-64", "square-lattice-16"],
          scheduling_policies: ["finish_first"],
          hooks: ["notify"],
          before_hooks: ["check_chip"],
          agent_tools: ["get_status"],
          knowledge: ["qubex-tasks"],
        }),
        plugin({ id: "qdash-slack", name: "Slack", status: "disabled", backends: ["slack"] }),
        plugin({ id: "bare", name: "Bare", version: "0.1.0" }),
      ],
    });
    render(<PluginsDiagnosticsCard />);

    expect(screen.getByRole("heading", { name: "Installed plugins 3" })).toBeTruthy();
    const qubex = within(pluginItem("Qubex"));
    expect(qubex.getByText("Enabled").className).toContain("badge-success");
    expect(qubex.getByText("v1.2.0")).toBeTruthy();
    expect(
      qubex.getByText(
        "Backend: qubex · Tasks for fake · 2 capabilities · 2 topologies · 1 scheduling policy · 2 hooks · 1 agent tool · knowledge",
      ),
    ).toBeTruthy();
    expect(qubex.queryByText("qdash_qubex:plugin")).toBeNull();
    expect(qubex.queryByText(/warning|missing/i)).toBeNull();

    const slack = within(pluginItem("Slack"));
    expect(slack.getByText("Disabled").className).toContain("badge-ghost");
    expect(slack.getByText("Turned off in plugins.yaml")).toBeTruthy();
    expect(within(pluginItem("Bare")).getByText("Contributes nothing")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("expands and collapses the details of one plugin", async () => {
    mocks.report = report({
      plugins: [
        plugin({
          backends: ["qubex"],
          tasks: ["qubex", "fake"],
          before_hooks: ["check_chip"],
          knowledge: ["qubex-tasks"],
          topologies: ["heavy-hex-64", "square-lattice-16"],
        }),
        plugin({ id: "qdash-slack", name: "Slack" }),
      ],
    });
    render(<PluginsDiagnosticsCard />);

    const qubex = expandPlugin("Qubex");
    expect(detail(qubex, "Plugin ID")).toBe("qdash-qubex");
    expect(detail(qubex, "Origin")).toBe("qdash_qubex:plugin");
    expect(detail(qubex, "SDK API")).toBe("1.0.0");
    expect(detail(qubex, "Package version")).toBeNull();
    expect(detail(qubex, "Backends")).toBe("qubex");
    expect(detail(qubex, "Adds tasks to")).toBe("qubex, fake");
    expect(detail(qubex, "Before-hooks")).toBe("check_chip");
    expect(detail(qubex, "Knowledge")).toBe("qubex-tasks");
    expect(detail(qubex, "Topologies")).toBe("heavy-hex-64, square-lattice-16");
    expect(detail(qubex, "Exporters")).toBeNull();
    expect(detail(pluginItem("Slack"), "Plugin ID")).toBeNull();
    await expectNoA11yViolations();

    const toggle = screen.getByRole("button", { name: "Qubex" });
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(detail(qubex, "Plugin ID")).toBeNull();
  });

  it("shows the delivery controls only in the details of an enabled plugin with hooks", () => {
    mocks.report = report({
      plugins: [
        plugin({ id: "qdash-slack", name: "Slack", hooks: ["slack-events"] }),
        plugin({ id: "off-lab", name: "Off lab", status: "disabled", hooks: ["off-events"] }),
        plugin({}),
      ],
    });
    render(<PluginsDiagnosticsCard />);
    expect(screen.queryByText(/^Delivery controls of/)).toBeNull();

    const slack = expandPlugin("Slack");
    expandPlugin("Off lab");
    expandPlugin("Qubex");

    expect(detail(slack, "Hooks")).toBe("slack-events");
    expect(within(slack).getByText("Delivery controls of qdash-slack")).toBeTruthy();
    expect(screen.getAllByText(/^Delivery controls of/)).toHaveLength(1);
  });

  it("shows the work pool of each configured backend", async () => {
    mocks.report = report({
      config: {
        default_backend: "qubex",
        configured_backends: ["qubex", "fast_lab"],
        backend_work_pools: { qubex: "user-flows-pool", fast_lab: "fast-lab-pool" },
        default_work_pool: "user-flows-pool",
        load_error: null,
      },
    });
    render(<PluginsDiagnosticsCard />);

    const table = within(screen.getByRole("table", { name: "Backend routing" }));
    expect(table.getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual([
      "Backend",
      "Work pool",
    ]);
    const [, qubex, fastLab] = table.getAllByRole("row");
    expect(within(qubex).getByText("qubex")).toBeTruthy();
    expect(within(qubex).getByText("Default")).toBeTruthy();
    expect(within(qubex).getByText("user-flows-pool")).toBeTruthy();
    expect(within(qubex).queryByText("Custom")).toBeNull();
    expect(within(fastLab).getByText("fast_lab")).toBeTruthy();
    expect(within(fastLab).queryByText("Default")).toBeNull();
    expect(within(fastLab).getByText("fast-lab-pool")).toBeTruthy();
    expect(within(fastLab).getByText("Custom")).toBeTruthy();
    expect(screen.queryByText(/default backend/i)).toBeNull();
    await expectNoA11yViolations();
  });

  it.each([
    ["", "No default backend set"],
    ["qubex", "Default backend qubex is not configured"],
  ])("shows empty backend routing with default backend %j", (defaultBackend, note) => {
    mocks.report = report({
      config: {
        default_backend: defaultBackend,
        configured_backends: [],
        backend_work_pools: {},
        default_work_pool: "user-flows-pool",
        load_error: null,
      },
    });
    render(<PluginsDiagnosticsCard />);

    const routing = section(/^Backend routing/);
    expect(within(routing).getByText("No backends configured")).toBeTruthy();
    expect(routing.textContent).toContain(note);
    expect(within(routing).queryByRole("table")).toBeNull();
  });

  it("explains why plugins.yaml could not be loaded", async () => {
    mocks.report = report({
      ok: false,
      config: {
        default_backend: "",
        configured_backends: [],
        backend_work_pools: {},
        default_work_pool: "user-flows-pool",
        load_error: "ValueError at plugins.py:42 (message withheld)",
      },
      issues: [
        {
          severity: "error",
          code: "plugins_config_error",
          source: "plugins.yaml",
          message: "config/app/plugins.yaml cannot be loaded",
        },
      ],
    });
    render(<PluginsDiagnosticsCard />);

    const routing = within(section("Backend routing"));
    expect(routing.getByText("plugins.yaml could not be loaded")).toBeTruthy();
    expect(routing.getByText("ValueError at plugins.py:42 (message withheld)")).toBeTruthy();
    expect(routing.queryByText(/default backend|No backends/i)).toBeNull();
    expect(screen.getByText("0 plugins · 0 agent tools · SDK API 1.0.0")).toBeTruthy();
    expect(screen.getByText("Issues found (1 error)")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("lists diagnostics issues with errors ahead of warnings", async () => {
    mocks.report = report({
      ok: false,
      issues: [
        {
          severity: "warning",
          code: "disabled-unknown",
          source: "config/app/plugins.yaml",
          message: "Disabled plugin qdash-foo is not installed",
        },
        {
          severity: "error",
          code: "sdk-api-mismatch",
          source: "qdash-old",
          message: "Plugin qdash-old needs SDK API 0",
        },
      ],
    });
    render(<PluginsDiagnosticsCard />);

    expect(screen.getByText("Issues found (1 error, 1 warning)").className).toContain(
      "badge-error",
    );
    const issues = within(screen.getByRole("list", { name: "Diagnostics" })).getAllByRole(
      "listitem",
    );
    expect(issues).toHaveLength(2);
    expect(issues[0].className).toContain("alert-error");
    const error = within(issues[0]);
    expect(error.getByText("Error:")).toBeTruthy();
    expect(error.getByText("Plugin qdash-old needs SDK API 0")).toBeTruthy();
    expect(error.getByText("sdk-api-mismatch")).toBeTruthy();
    expect(error.getByText("· qdash-old")).toBeTruthy();
    expect(issues[1].className).toContain("alert-warning");
    const warning = within(issues[1]);
    expect(warning.getByText("Warning:")).toBeTruthy();
    expect(warning.getByText("Disabled plugin qdash-foo is not installed")).toBeTruthy();
    expect(warning.getByText("disabled-unknown")).toBeTruthy();
    expect(warning.getByText("· config/app/plugins.yaml")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("marks a setup with only warnings as a warning", () => {
    mocks.report = report({
      issues: [{ severity: "warning", code: "w", message: "m" }],
    });
    render(<PluginsDiagnosticsCard />);

    expect(screen.getByText("Issues found (1 warning)").className).toContain("badge-warning");
  });

  it("lists plugin agent tools with their access and input schema", async () => {
    mocks.report = report();
    mocks.tools = [
      getStatusTool,
      {
        plugin_id: "qdash-qubex",
        name: "reset_box",
        description: "Reset a control box",
        input_schema: { type: "object" },
        read_only: false,
      },
    ];
    render(<PluginsDiagnosticsCard />);

    expect(screen.getByText("get_status")).toBeTruthy();
    expect(screen.getByText("Read-only")).toBeTruthy();
    expect(screen.getByText("Write")).toBeTruthy();
    expect(screen.getByText("Reset a control box")).toBeTruthy();

    const toggle = screen.getByRole("button", { name: "Schema of get_status from qdash-qubex" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText(/"chip_id"/)).toBeNull();
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText(/"chip_id"/).id).toBe(toggle.getAttribute("aria-controls"));
    expect(
      screen
        .getByRole("button", { name: "Schema of reset_box from qdash-qubex" })
        .getAttribute("aria-expanded"),
    ).toBe("false");
    await expectNoA11yViolations();

    fireEvent.click(toggle);
    expect(screen.queryByText(/"chip_id"/)).toBeNull();
  });

  it("distinguishes the schemas of same-named tools from different plugins", async () => {
    mocks.report = report();
    mocks.tools = [
      getStatusTool,
      { ...getStatusTool, plugin_id: "vendor-lab", input_schema: { title: "VendorStatus" } },
    ];
    render(<PluginsDiagnosticsCard />);

    fireEvent.click(screen.getByRole("button", { name: "Schema of get_status from vendor-lab" }));
    expect(screen.getByText(/VendorStatus/)).toBeTruthy();
    expect(
      screen
        .getByRole("button", { name: "Schema of get_status from qdash-qubex" })
        .getAttribute("aria-expanded"),
    ).toBe("false");
    await expectNoA11yViolations();
  });

  it("refetches the plugins, agent tools and hook settings on refresh", () => {
    mocks.report = report();
    render(<PluginsDiagnosticsCard />);

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));

    expect(mocks.refetchPlugins).toHaveBeenCalledTimes(1);
    expect(mocks.refetchTools).toHaveBeenCalledTimes(1);
    expect(mocks.invalidateQueries).toHaveBeenCalledExactlyOnceWith({
      queryKey: ["admin-plugin-hooks"],
    });
  });
});

describe("AdminPageContent plugins tab", () => {
  afterEach(() => {
    cleanup();
    mocks.report = undefined;
  });

  it("flags plugin errors on the tab and opens the plugins panel", async () => {
    mocks.report = report({
      ok: false,
      plugins: [plugin({})],
      issues: [{ severity: "error", code: "load-failed", message: "Import failed" }],
    });
    await renderAdmin(<AdminPageContent />);

    const tab = screen.getByRole("tab", { name: "Plugins (1) has errors" });
    fireEvent.click(tab);
    expect(await screen.findByRole("heading", { name: "Plugins" })).toBeTruthy();

    expect(tab.getAttribute("aria-selected")).toBe("true");
    expect(screen.getByText("Import failed")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("omits the error flag when the plugins are healthy", async () => {
    mocks.report = report();
    await renderAdmin(<AdminPageContent />);

    expect(screen.getByRole("tab", { name: "Plugins (0)" })).toBeTruthy();
  });
});

describe("PluginsDiagnosticsCard plugin status", () => {
  afterEach(() => {
    cleanup();
    mocks.report = undefined;
  });

  it("shows why each plugin is not used", async () => {
    mocks.report = report({
      ok: false,
      plugins: [
        plugin({
          id: "future-lab",
          name: "future-lab",
          version: null,
          required_sdk_api_version: "2.0.0",
          distribution_version: null,
          status: "incompatible",
          compatibility_status: "incompatible",
        }),
        plugin({
          id: "vendor-lab",
          name: "vendor-lab",
          version: null,
          required_sdk_api_version: null,
          distribution_version: "3.1.0",
          status: "unavailable",
          compatibility_status: "unknown",
          missing_dependencies: ["lab_vendor_driver"],
        }),
        plugin({
          id: "broken-lab",
          name: "broken-lab",
          version: null,
          required_sdk_api_version: null,
          distribution_version: null,
          status: "failed",
          compatibility_status: "unknown",
        }),
      ],
      issues: [
        {
          severity: "error",
          code: "incompatible_plugin",
          message: "Plugin 'future-lab' requires qdash-plugin-sdk API 2.0.0",
        },
      ],
    });
    render(<PluginsDiagnosticsCard />);

    const future = expandPlugin("future-lab");
    expect(within(future).getByText("Incompatible").className).toContain("badge-error");
    expect(within(future).getByText("Built for SDK API 2.0.0")).toBeTruthy();
    expect(detail(future, "SDK API")).toBe("2.0.0");
    expect(within(future).getByText("Contributions are unknown until it loads")).toBeTruthy();

    const vendor = pluginItem("vendor-lab");
    expect(within(vendor).getByText("Unavailable").className).toContain("badge-warning");
    expect(within(vendor).getByText("Missing lab_vendor_driver")).toBeTruthy();
    expect(within(vendor).getByText("1 missing dependency")).toBeTruthy();
    expandPlugin("vendor-lab");
    expect(detail(vendor, "Missing dependencies")).toBe("lab_vendor_driver");
    expect(detail(vendor, "SDK API")).toBeNull();
    expect(detail(vendor, "Package version")).toBe("3.1.0");

    const broken = within(pluginItem("broken-lab"));
    expect(broken.getByText("Failed").className).toContain("badge-error");
    expect(broken.getByText("Not loaded; see the issues above")).toBeTruthy();
    expect(broken.queryByText(/^v/)).toBeNull();
    await expectNoA11yViolations();
  });

  it("lists backend capabilities and warnings of an enabled plugin", async () => {
    mocks.report = report({
      plugins: [
        plugin({
          backends: ["qubex", "bare"],
          distribution_version: "1.2.1",
          capabilities: { qubex: ["FluxTuning", "FastReset"], bare: [] },
          warnings: ["Plugin 'qdash-qubex' adds tasks to backend 'fake', which nothing provides"],
        }),
      ],
    });
    render(<PluginsDiagnosticsCard />);

    const collapsed = within(pluginItem("Qubex"));
    expect(collapsed.getByText("1 warning")).toBeTruthy();
    expect(collapsed.getByText("Backends: qubex, bare · 2 capabilities")).toBeTruthy();
    expect(collapsed.queryByRole("list", { name: "Warnings" })).toBeNull();

    const item = expandPlugin("Qubex");
    expect(detail(item, "Capabilities")).toBe("qubex: FluxTuning, FastReset");
    expect(detail(item, "Package version")).toBe("1.2.1");
    expect(detail(item, "Missing dependencies")).toBeNull();
    expect(within(item).getByRole("list", { name: "Warnings" }).textContent).toBe(
      "Plugin 'qdash-qubex' adds tasks to backend 'fake', which nothing provides",
    );
    await expectNoA11yViolations();
  });

  it("omits the backend from the capabilities of a sole backend", () => {
    mocks.report = report({
      plugins: [
        plugin({ backends: ["qubex"], capabilities: { qubex: ["FluxTuning", "FastReset"] } }),
      ],
    });
    render(<PluginsDiagnosticsCard />);

    expect(detail(expandPlugin("Qubex"), "Capabilities")).toBe("FluxTuning, FastReset");
  });

  it("groups the capabilities of several backends", () => {
    mocks.report = report({
      plugins: [plugin({ capabilities: { qubex: ["FluxTuning"], fake: ["FastReset"] } })],
    });
    render(<PluginsDiagnosticsCard />);

    const item = expandPlugin("Qubex");
    expect(within(item).getByText("qubex: FluxTuning")).toBeTruthy();
    expect(within(item).getByText("fake: FastReset")).toBeTruthy();
  });

  it("lists what a loaded plugin with an incompatible manifest contributes", async () => {
    mocks.report = report({
      ok: false,
      plugins: [
        plugin({
          id: "future-manifest",
          name: "future-manifest",
          backends: ["future_lab"],
          status: "incompatible",
          compatibility_status: "incompatible",
        }),
        plugin({ id: "off-lab", name: "off-lab", status: "disabled", version: null }),
      ],
    });
    render(<PluginsDiagnosticsCard />);

    const future = expandPlugin("future-manifest");
    expect(within(future).getByText("Incompatible").className).toContain("badge-error");
    expect(detail(future, "Backends")).toBe("future_lab");
    const off = expandPlugin("off-lab");
    expect(within(off).getByText("Contributions are unknown until it loads")).toBeTruthy();
    expect(within(off).queryByText("Contributes nothing")).toBeNull();
    await expectNoA11yViolations();
  });
});
