import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { PluginList } from "@/features/admin/PluginList";
import type { PluginHookSetting, PluginInfo } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

const api = vi.hoisted(() => ({ request: vi.fn() }));

vi.mock("@/lib/api/custom-instance", () => ({ customInstance: api.request }));

const EVENTS = [
  "execution.started",
  "execution.completed",
  "task.completed",
  "task.failed",
  "parameters.updated",
  "forum.post.created",
  "forum.reply.created",
  "forum.status.changed",
  "agent.intervention",
  "agent.session",
];
const FORUM = EVENTS.filter((event) => event.startsWith("forum."));
const HOOK_URL = "/admin/plugins/lab-chat/hooks/lab-events";

function hook(overrides: Partial<PluginHookSetting> = {}): PluginHookSetting {
  return {
    plugin_id: "lab-chat",
    plugin_name: "Lab chat",
    hook_name: "lab-events",
    subscribed_events: EVENTS,
    subscribes_to_all: false,
    enabled: true,
    muted_until: null,
    is_muted: false,
    events: null,
    is_overridden: false,
    updated_at: null,
    updated_by: null,
    ...overrides,
  };
}

function plugin(overrides: Partial<PluginInfo> = {}): PluginInfo {
  return {
    id: "lab-chat",
    name: "Lab chat",
    origin: "lab_chat:plugin",
    status: "enabled",
    compatibility_status: "compatible",
    backends: [],
    tasks: [],
    target_planners: [],
    scheduling_policies: [],
    hooks: ["lab-events"],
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

/** The settings the fake API stores; a PUT or DELETE changes them. */
let stored: PluginHookSetting[];

type Request = { url: string; method: string; data?: Partial<PluginHookSetting> };

function writes(): Request[] {
  return api.request.mock.calls
    .map(([request]) => request as Request)
    .filter(({ method }) => method !== "GET");
}

/** Renders the plugins with their details, which hold the controls, expanded. */
function renderPlugins(plugins: PluginInfo[] = [plugin()]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <PluginList plugins={plugins} />
    </QueryClientProvider>,
  );
  for (const toggle of screen.getAllByRole("button", { expanded: false })) fireEvent.click(toggle);
}

async function renderHook(overrides: Partial<PluginHookSetting> = {}) {
  stored = [hook(overrides)];
  renderPlugins();
  return within(await screen.findByRole("region", { name: "Delivery to lab-events" }));
}

function checkbox(name: RegExp): HTMLInputElement {
  return screen.getByRole<HTMLInputElement>("checkbox", { name });
}

async function expectSaved(data: Partial<PluginHookSetting>) {
  await waitFor(() => expect(writes()).toHaveLength(1));
  expect(writes()[0]).toMatchObject({ url: HOOK_URL, method: "PUT", data });
  await waitFor(() => expect(screen.queryByLabelText("Saving")).toBeNull());
}

describe("PluginHookControls", () => {
  beforeEach(() => {
    stored = [hook()];
    api.request.mockImplementation(async ({ method, data }: Request) => {
      if (method === "PUT") stored = [{ ...stored[0], ...data, is_overridden: true }];
      if (method === "DELETE") stored = [hook()];
      return { data: method === "GET" ? { hooks: stored } : stored[0] };
    });
  });

  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
  });

  it("shows controls only for enabled plugins with hooks", async () => {
    renderPlugins([
      plugin(),
      plugin({ id: "off", name: "Off", status: "disabled" }),
      plugin({ id: "failed", name: "Failed lab", status: "failed" }),
      plugin({ id: "missing", name: "Missing", status: "unavailable" }),
      plugin({ id: "old", name: "Old", status: "incompatible" }),
      plugin({ id: "bare", name: "Bare", hooks: [] }),
    ]);

    await screen.findByRole("region", { name: "Delivery to lab-events" });
    expect(screen.getAllByRole("heading", { name: "Event delivery" })).toHaveLength(1);
    expect(screen.getByText(/deployment configuration/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Reset to default" })).toBeNull();
    await expectNoA11yViolations();
  });

  it("asks for no settings when no plugin has controls", () => {
    renderPlugins([plugin({ status: "disabled" }), plugin({ id: "bare", hooks: [] })]);

    expect(api.request).not.toHaveBeenCalled();
  });

  it("reports settings that cannot be loaded", async () => {
    api.request.mockRejectedValue(new Error("offline"));
    renderPlugins();

    expect((await screen.findByRole("alert")).textContent).toBe("Failed to load delivery controls");
  });

  it("turns delivery off and keeps the other settings", async () => {
    const item = await renderHook({ events: ["task.failed"], is_overridden: true });

    fireEvent.click(item.getByRole("switch", { name: "Delivery enabled" }));

    await expectSaved({ enabled: false, muted_until: null, events: ["task.failed"] });
    expect(item.getByRole<HTMLInputElement>("switch").checked).toBe(false);
  });

  it.each([
    ["Mute 30m", 30],
    ["Mute 1h", 60],
  ])("%s mutes for %i minutes", async (name, minutes) => {
    const item = await renderHook();
    const before = Date.now();

    fireEvent.click(item.getByRole("button", { name }));

    await expectSaved({ enabled: true, events: null });
    const mutedFor = Date.parse(writes()[0].data?.muted_until ?? "") - before;
    expect(mutedFor).toBeGreaterThanOrEqual(minutes * 60_000);
    expect(mutedFor).toBeLessThan((minutes + 1) * 60_000);
  });

  it("shows when a mute ends and unmutes", async () => {
    const item = await renderHook({
      muted_until: "2099-01-01T00:00:00Z",
      is_muted: true,
      is_overridden: true,
    });
    expect(item.getByText(/^Muted until 2099-01-01/)).toBeTruthy();
    expect(item.queryByRole("button", { name: "Mute 1h" })).toBeNull();
    await expectNoA11yViolations();

    fireEvent.click(item.getByRole("button", { name: "Unmute" }));

    await expectSaved({ enabled: true, muted_until: null, events: null });
  });

  it("groups events by category and describes them", async () => {
    await renderHook({ subscribed_events: [...EVENTS, "fridge.warm"] });

    const names = screen
      .getAllByRole("group")
      .map((group) => group.querySelector("legend")?.textContent);
    expect(names).toEqual([
      "Execution & tasks events",
      "Forum events",
      "Agent events",
      "Other events",
    ]);
    const tasks = within(screen.getByRole("group", { name: "Execution & tasks events" }));
    expect(tasks.getAllByRole("checkbox")).toHaveLength(6);
    expect(tasks.getAllByRole("listitem")[0].textContent).toContain("Task failedtask.failed");
    const other = within(screen.getByRole("group", { name: "Other events" }));
    expect(other.getByRole("checkbox", { name: "fridge.warm" })).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("turns one event off", async () => {
    await renderHook();

    fireEvent.click(checkbox(/forum\.reply\.created/));

    await expectSaved({ events: EVENTS.filter((event) => event !== "forum.reply.created") });
    expect(checkbox(/forum\.reply\.created/).checked).toBe(false);
    expect(checkbox(/^All Forum events/).checked).toBe(false);
    expect(checkbox(/^All Forum events/).indeterminate).toBe(true);
    expect(checkbox(/^All Agent events/).checked).toBe(true);
  });

  it("turns a whole category off and leaves the others on", async () => {
    await renderHook();

    fireEvent.click(checkbox(/^All Forum events/));

    await expectSaved({ events: EVENTS.filter((event) => !FORUM.includes(event)) });
    expect(checkbox(/forum\.post\.created/).checked).toBe(false);
    expect(checkbox(/^All Forum events/).indeterminate).toBe(false);
    expect(checkbox(/task\.failed/).checked).toBe(true);
  });

  it("completes a partly selected category", async () => {
    await renderHook({ events: ["task.failed", "forum.post.created"], is_overridden: true });

    fireEvent.click(checkbox(/^All Forum events/));

    await expectSaved({ events: ["task.failed", ...FORUM] });
  });

  it("leaves the choice to the plugin once every event is on", async () => {
    await renderHook({
      events: EVENTS.filter((event) => event !== "task.failed"),
      is_overridden: true,
    });

    fireEvent.click(checkbox(/task\.failed/));

    await expectSaved({ events: null });
  });

  it("drops stored events the hook no longer receives", async () => {
    await renderHook({ events: ["task.failed", "task.retired"], is_overridden: true });

    fireEvent.click(checkbox(/task\.completed/));

    await expectSaved({ events: ["task.completed", "task.failed"] });
  });

  it.each([
    ["Delivery enabled", { is_muted: false }, { enabled: false, muted_until: null }],
    ["Mute 1h", { is_muted: false }, { enabled: true }],
    ["Unmute", { is_muted: true }, { enabled: true, muted_until: null }],
  ])("%s saves no event the hook no longer receives", async (name, state, saved) => {
    const item = await renderHook({
      ...state,
      muted_until: state.is_muted ? "2099-01-01T00:00:00Z" : null,
      events: ["task.failed", "task.retired"],
      is_overridden: true,
    });

    const role = name === "Delivery enabled" ? "switch" : "button";
    fireEvent.click(item.getByRole(role, { name }));

    await expectSaved({ ...saved, events: ["task.failed"] });
  });

  it.each([
    ["an empty list", { events: [] }, []],
    ["only retired events", { events: ["task.retired"] }, []],
    [
      "events a catch-all hook may receive",
      { events: ["future.event"], subscribes_to_all: true },
      ["future.event"],
    ],
  ])("keeps blocking the other events with %s", async (_, overrides, events) => {
    const item = await renderHook({ ...overrides, is_overridden: true });

    fireEvent.click(item.getByRole("switch"));

    await expectSaved({ enabled: false, events });
  });

  it.each([
    ["save", "Mute 1h", "Unmute"],
    ["reset", "Reset to default", "Mute 1h"],
  ])("keeps a successful %s when the refresh fails", async (_, action, shown) => {
    const item = await renderHook({ events: ["task.failed"], is_overridden: true });
    const answer = api.request.getMockImplementation();
    api.request.mockImplementation(async (request: Request) => {
      if (request.method === "GET") throw new Error("offline");
      const response = await answer?.(request);
      return { data: { ...response.data, is_muted: Boolean(response.data.muted_until) } };
    });

    fireEvent.click(item.getByRole("button", { name: action }));

    expect((await screen.findByRole("alert")).textContent).toContain("Failed to refresh");
    await waitFor(() => expect(screen.queryByLabelText("Saving")).toBeNull());
    expect(item.getByRole("button", { name: shown })).toBeTruthy();

    // The next save builds on the saved settings, not on those loaded before.
    const [{ muted_until: mutedUntil, events }] = stored;
    fireEvent.click(item.getByRole("switch"));
    await waitFor(() => expect(writes()).toHaveLength(2));
    expect(writes()[1].data).toEqual({ enabled: false, muted_until: mutedUntil, events });
  });

  it("resets an override", async () => {
    const item = await renderHook({
      enabled: false,
      is_overridden: true,
      updated_at: "2026-01-02T03:04:00Z",
      updated_by: "root",
    });
    expect(item.getByText(/by root$/)).toBeTruthy();

    fireEvent.click(item.getByRole("button", { name: "Reset to default" }));

    await waitFor(() => expect(item.getByRole<HTMLInputElement>("switch").checked).toBe(true));
    expect(writes()).toEqual([expect.objectContaining({ url: HOOK_URL, method: "DELETE" })]);
    expect(item.queryByRole("button", { name: "Reset to default" })).toBeNull();
  });

  it("explains a failed save and shows the stored settings again", async () => {
    const item = await renderHook();
    api.request.mockImplementation(async ({ method }: Request) => {
      if (method === "GET") return { data: { hooks: stored } };
      throw Object.assign(new Error("Request failed"), {
        response: { status: 404, data: { detail: "No enabled plugin declares the hook" } },
      });
    });

    fireEvent.click(item.getByRole("switch"));

    expect((await item.findByRole("alert")).textContent).toBe(
      "No enabled plugin declares the hook",
    );
    expect(item.getByRole<HTMLInputElement>("switch").checked).toBe(true);
  });
});
