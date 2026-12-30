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
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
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
    schedulers: [],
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

function section(name: string): HTMLElement {
  return screen.getByRole("heading", { name }).parentElement as HTMLElement;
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
    expect(screen.getByText("SDK API").textContent).toBe("SDK API 2.0.0");
    expect(screen.getByText("No plugins installed")).toBeTruthy();
    expect(screen.getByText("No plugin agent tools")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Diagnostics" })).toBeNull();
    await expectNoA11yViolations();
  });

  it("lists enabled and disabled plugins with what they contribute", async () => {
    mocks.report = report({
      plugins: [
        plugin({
          backends: ["qubex"],
          tasks: ["qubex", "fake"],
          before_hooks: ["check_chip"],
          agent_tools: ["get_status"],
        }),
        plugin({
          id: "qdash-slack",
          name: "Slack",
          status: "disabled",
          origin: "qdash_slack:plugin",
        }),
      ],
    });
    render(<PluginsDiagnosticsCard />);

    expect(screen.getByRole("heading", { name: "Installed plugins (2)" })).toBeTruthy();
    const items = screen.getAllByRole("listitem");
    const qubex = items.find((item) => within(item).queryByRole("heading", { name: "Qubex" }));
    const slack = items.find((item) => within(item).queryByRole("heading", { name: "Slack" }));
    if (!qubex || !slack) throw new Error("plugin items not rendered");

    expect(within(qubex).getByText("Enabled")).toBeTruthy();
    expect(within(qubex).getByText(/v1\.2\.0/)).toBeTruthy();
    expect(within(qubex).getByText("qdash_qubex:plugin")).toBeTruthy();
    expect(within(qubex).getByText("Backends")).toBeTruthy();
    expect(within(qubex).getByText("Adds tasks to")).toBeTruthy();
    expect(within(qubex).getByText("fake")).toBeTruthy();
    expect(within(qubex).getByText("Before-hooks")).toBeTruthy();
    expect(within(qubex).getByText("check_chip")).toBeTruthy();
    expect(within(qubex).queryByText("Exporters")).toBeNull();

    expect(within(slack).getByText("Disabled")).toBeTruthy();
    expect(within(slack).getByText("Contributes nothing")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("lists the knowledge and topologies a plugin contributes", async () => {
    mocks.report = report({
      plugins: [
        plugin({
          backends: ["qubex"],
          knowledge: ["qubex-tasks"],
          topologies: ["heavy-hex-64", "square-lattice-16"],
        }),
      ],
    });
    render(<PluginsDiagnosticsCard />);

    const qubex = screen.getByRole("heading", { name: "Qubex" }).closest("li") as HTMLElement;
    expect(within(qubex).getByText("Knowledge")).toBeTruthy();
    expect(within(qubex).getByText("qubex-tasks")).toBeTruthy();
    expect(within(qubex).getByText("Topologies")).toBeTruthy();
    expect(within(qubex).getByText("heavy-hex-64")).toBeTruthy();
    expect(within(qubex).getByText("square-lattice-16")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("shows the default backend and the work pool of each configured backend", async () => {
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

    const config = section("Deployment configuration");
    expect(within(config).getByText("Default backend")).toBeTruthy();
    expect(within(config).getByText("Backends (2)")).toBeTruthy();
    const [qubex, fastLab] = within(config).getAllByRole("listitem");
    expect(within(qubex).getByText("qubex")).toBeTruthy();
    expect(within(qubex).getByText("Default")).toBeTruthy();
    expect(within(qubex).getByText("user-flows-pool").className).toContain("badge-ghost");
    expect(within(qubex).getByText("Default work pool")).toBeTruthy();
    expect(within(fastLab).getByText("fast_lab")).toBeTruthy();
    expect(within(fastLab).queryByText("Default")).toBeNull();
    expect(within(fastLab).getByText("fast-lab-pool").className).toContain("badge-info");
    expect(within(fastLab).getByText("Custom work pool")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("shows an empty deployment configuration", () => {
    mocks.report = report({
      config: {
        default_backend: "",
        configured_backends: [],
        backend_work_pools: {},
        default_work_pool: "user-flows-pool",
        load_error: null,
      },
    });
    render(<PluginsDiagnosticsCard />);

    const config = section("Deployment configuration");
    expect(within(config).getByText("Not set")).toBeTruthy();
    expect(within(config).getByText("None configured")).toBeTruthy();
    expect(within(config).queryAllByRole("listitem")).toHaveLength(0);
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

    const config = section("Deployment configuration");
    expect(within(config).getByText("plugins.yaml cannot be loaded")).toBeTruthy();
    expect(within(config).getByText("ValueError at plugins.py:42 (message withheld)")).toBeTruthy();
    expect(within(config).queryByText("Default backend")).toBeNull();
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
    const issues = within(
      screen.getByRole("heading", { name: "Diagnostics" }).parentElement as HTMLElement,
    ).getAllByRole("listitem");
    expect(issues).toHaveLength(2);
    expect(issues[0].className).toContain("alert-error");
    expect(within(issues[0]).getByText("Error")).toBeTruthy();
    expect(within(issues[0]).getByText("sdk-api-mismatch")).toBeTruthy();
    expect(within(issues[0]).getByText("qdash-old")).toBeTruthy();
    expect(within(issues[0]).getByText("Plugin qdash-old needs SDK API 0")).toBeTruthy();
    expect(issues[1].className).toContain("alert-warning");
    expect(within(issues[1]).getByText("Warning")).toBeTruthy();
    expect(within(issues[1]).getByText("config/app/plugins.yaml")).toBeTruthy();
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

    const summary = screen.getByText("Input schema of get_status");
    const details = summary.closest("details");
    expect(details?.open).toBe(false);
    fireEvent.click(summary);
    expect(details?.open).toBe(true);
    expect(details?.querySelector("pre")?.textContent).toContain('"chip_id"');
    await expectNoA11yViolations();
  });

  it("refetches the plugins and agent tools on refresh", () => {
    mocks.report = report();
    render(<PluginsDiagnosticsCard />);

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));

    expect(mocks.refetchPlugins).toHaveBeenCalledTimes(1);
    expect(mocks.refetchTools).toHaveBeenCalledTimes(1);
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

function pluginItem(name: string): HTMLElement {
  const item = screen.getByRole("heading", { name }).closest("li");
  if (!item) throw new Error(`no plugin item for ${name}`);
  return item;
}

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

    const future = within(pluginItem("future-lab"));
    expect(future.getByText("Incompatible").className).toContain("badge-error");
    expect(future.getByText("2.0.0")).toBeTruthy();
    expect(future.getByText("Not loaded; the diagnostics above say why")).toBeTruthy();
    expect(future.queryByText("Contributes nothing")).toBeNull();

    const vendor = within(pluginItem("vendor-lab"));
    expect(vendor.getByText("Unavailable").className).toContain("badge-warning");
    expect(vendor.getByText("Missing dependencies")).toBeTruthy();
    expect(vendor.getByText("lab_vendor_driver")).toBeTruthy();
    expect(vendor.queryByText(/SDK API/)).toBeNull();
    expect(vendor.getByText(/package v3\.1\.0/)).toBeTruthy();

    const broken = within(pluginItem("broken-lab"));
    expect(broken.getByText("Failed").className).toContain("badge-error");
    expect(broken.queryByText(/ · v/)).toBeNull();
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

    const item = within(pluginItem("Qubex"));
    expect(item.getByText("Enabled").className).toContain("badge-success");
    expect(item.getByText("Capabilities")).toBeTruthy();
    expect(item.getByText("qubex: FluxTuning")).toBeTruthy();
    expect(item.getByText("qubex: FastReset")).toBeTruthy();
    expect(item.queryByText(/^bare:/)).toBeNull();
    expect(item.getByText(/package v1\.2\.1/)).toBeTruthy();
    expect(item.getByText("Warnings")).toBeTruthy();
    expect(
      item.getByText("Plugin 'qdash-qubex' adds tasks to backend 'fake', which nothing provides"),
    ).toBeTruthy();
    expect(item.queryByText("Missing dependencies")).toBeNull();
    await expectNoA11yViolations();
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

    const future = within(pluginItem("future-manifest"));
    expect(future.getByText("Incompatible").className).toContain("badge-error");
    expect(future.getByText("future_lab")).toBeTruthy();
    expect(future.queryByText("Not loaded; the diagnostics above say why")).toBeNull();
    const off = within(pluginItem("off-lab"));
    expect(off.getByText("Disabled").className).toContain("badge-neutral");
    expect(off.queryByText("Not loaded; the diagnostics above say why")).toBeNull();
    await expectNoA11yViolations();
  });
});
