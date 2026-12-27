import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render as renderBare,
  screen,
  waitFor,
} from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import type { DashboardTemplateResponse } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";
import { resetFeatures, setFeatureUnavailable } from "@/test/runtimeCapabilities";

import { DashboardFormDialog } from "../DashboardFormDialog";

const COLLISION: DashboardTemplateResponse = {
  template_id: "frequency-collision-map",
  name: "Frequency Collision Map",
  description: "Collision checks on the topology",
  panel_count: 8,
  panel_types: ["markdown", "metric_script", "qubit_metric"],
};

const previewTemplate = vi.hoisted(() => vi.fn());

vi.mock(
  "@/contexts/RuntimeCapabilitiesContext",
  async () => (await import("@/test/runtimeCapabilities")).runtimeCapabilitiesMocks,
);

const templatesQuery = vi.hoisted(() => ({
  state: {
    data: undefined as { data: { templates: DashboardTemplateResponse[] } } | undefined,
    isLoading: true,
    isError: false,
    isFetching: false,
    error: null as unknown,
    refetch: vi.fn(),
  },
  listeners: new Set<() => void>(),
  set(patch: Partial<(typeof templatesQuery)["state"]>) {
    Object.assign(templatesQuery.state, patch);
    for (const listener of templatesQuery.listeners) listener();
  },
}));

vi.mock("@/client/dashboard/dashboard", async () => {
  const { useEffect, useReducer } = await import("react");
  return {
    getPreviewDashboardTemplateQueryOptions: (id: string, options: { query: object }) => ({
      queryKey: ["template-preview", id],
      queryFn: () => previewTemplate(id),
      ...options.query,
    }),
    useListDashboardTemplates: () => {
      const [, rerender] = useReducer((n: number) => n + 1, 0);
      useEffect(() => {
        templatesQuery.listeners.add(rerender);
        return () => {
          templatesQuery.listeners.delete(rerender);
        };
      }, []);
      return { ...templatesQuery.state };
    },
  };
});

vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({
    data: {
      data: {
        chips: [
          { chip_id: "chip-old", installed_at: "2026-01-01T00:00:00Z", activity_status: "active" },
          { chip_id: "chip-new", installed_at: "2026-06-01T00:00:00Z", activity_status: "active" },
        ],
      },
    },
  }),
}));

function render(ui: ReactElement) {
  return renderBare(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);
}

function renderCreate() {
  const onSubmit = vi.fn();
  render(
    <DashboardFormDialog
      open
      mode="create"
      pending={false}
      error={null}
      onOpenChange={vi.fn()}
      onSubmit={onSubmit}
    />,
  );
  return onSubmit;
}

describe("DashboardFormDialog (create)", () => {
  beforeEach(() => {
    templatesQuery.set({
      data: undefined,
      isLoading: true,
      isError: false,
      isFetching: false,
      error: null,
    });
  });

  afterEach(() => {
    cleanup();
    resetFeatures();
    vi.clearAllMocks();
  });

  it("waits for templates, then defaults to the first one and names the dashboard after it", () => {
    const onSubmit = renderCreate();

    expect(screen.getByLabelText("Loading templates")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "" } });
    // Nothing is created on the user's behalf before the choice is known.
    expect(screen.getByRole("button", { name: "Create dashboard" })).toBeDisabled();

    act(() => templatesQuery.set({ data: { data: { templates: [COLLISION] } }, isLoading: false }));

    expect(screen.getByRole("radio", { name: /Frequency Collision Map/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /Blank dashboard/ })).not.toBeChecked();
    expect(screen.getByLabelText("Name")).toHaveValue("Frequency Collision Map");
    // The newest chip is preselected and sharing stays private.
    expect(screen.getByLabelText("Chip")).toHaveValue("chip-new");
    expect(screen.getByRole("radio", { name: /Private/ })).toBeChecked();

    fireEvent.click(screen.getByRole("button", { name: "Create dashboard" }));
    expect(onSubmit).toHaveBeenCalledWith({
      name: "Frequency Collision Map",
      description: "",
      visibility: "private",
      chip_id: "chip-new",
      template_id: "frequency-collision-map",
    });
  });

  it("keeps a name the user typed when the template choice changes", () => {
    const onSubmit = renderCreate();
    act(() => templatesQuery.set({ data: { data: { templates: [COLLISION] } }, isLoading: false }));

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Cool-down 12" } });
    fireEvent.click(screen.getByRole("radio", { name: /Blank dashboard/ }));
    expect(screen.getByLabelText("Name")).toHaveValue("Cool-down 12");
    fireEvent.click(screen.getByRole("radio", { name: /Frequency Collision Map/ }));
    expect(screen.getByLabelText("Name")).toHaveValue("Cool-down 12");

    fireEvent.click(screen.getByRole("radio", { name: /Blank dashboard/ }));
    fireEvent.click(screen.getByRole("button", { name: "Create dashboard" }));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ name: "Cool-down 12", template_id: null });
  });

  it("refills the name from the template after the user clears it", () => {
    renderCreate();
    act(() => templatesQuery.set({ data: { data: { templates: [COLLISION] } }, isLoading: false }));

    fireEvent.click(screen.getByRole("radio", { name: /Blank dashboard/ }));
    expect(screen.getByLabelText("Name")).toHaveValue("");
    fireEvent.click(screen.getByRole("radio", { name: /Frequency Collision Map/ }));
    expect(screen.getByLabelText("Name")).toHaveValue("Frequency Collision Map");
  });

  describe("without the metric script runner", () => {
    const loaded = { data: { data: { templates: [COLLISION] } }, isLoading: false };
    const collision = () => screen.getByRole("radio", { name: /Frequency Collision Map/ });
    const blank = () => screen.getByRole("radio", { name: /Blank dashboard/ });

    beforeEach(() => setFeatureUnavailable("metric_script_runner", "Docker Compose only."));

    it("offers no template that would add a script, and starts blank", async () => {
      previewTemplate.mockResolvedValue({ data: { scripts_to_create: [{ name: "Checks" }] } });
      const onSubmit = renderCreate();
      act(() => templatesQuery.set(loaded));
      // Nothing is chosen or created until QDash says what the template needs.
      expect(collision()).toBeDisabled();
      expect(blank()).not.toBeChecked();

      await waitFor(() => expect(blank()).toBeChecked());
      expect(collision()).toBeDisabled();
      expect(collision()).toHaveAccessibleDescription(/Docker Compose only\./);
      const notice = screen.getByRole("note");
      expect(notice).toHaveTextContent("Not available here: Frequency Collision Map");
      await expectNoA11yViolations(screen.getByRole("dialog"));

      expect(screen.getByLabelText("Name")).toHaveValue("");
      fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Manual" } });
      fireEvent.click(screen.getByRole("button", { name: "Create dashboard" }));
      expect(onSubmit.mock.calls[0][0]).toMatchObject({ name: "Manual", template_id: null });
    });

    it("keeps a template whose scripts the project already has", async () => {
      previewTemplate.mockResolvedValue({ data: { scripts_to_create: [] } });
      const onSubmit = renderCreate();
      act(() => templatesQuery.set(loaded));

      await waitFor(() => expect(collision()).toBeChecked());
      expect(screen.queryByRole("note")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Create dashboard" }));
      expect(onSubmit.mock.calls[0][0]).toMatchObject({ template_id: "frequency-collision-map" });
    });

    it("keeps Blank dashboard when the user chose it before the check ended", async () => {
      let finishCheck: (preview: unknown) => void = () => {};
      previewTemplate.mockReturnValue(new Promise((resolve) => (finishCheck = resolve)));
      const onSubmit = renderCreate();
      act(() => templatesQuery.set(loaded));
      fireEvent.click(blank());

      await act(async () => finishCheck({ data: { scripts_to_create: [] } }));

      await waitFor(() => expect(collision()).toBeEnabled());
      expect(blank()).toBeChecked();
      expect(screen.getByLabelText("Name")).toHaveValue("");
      fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Manual" } });
      fireEvent.click(screen.getByRole("button", { name: "Create dashboard" }));
      expect(onSubmit.mock.calls[0][0]).toMatchObject({ name: "Manual", template_id: null });
    });

    it("blocks a template that cannot be checked", async () => {
      previewTemplate.mockRejectedValue(new Error("unreachable"));
      renderCreate();
      act(() => templatesQuery.set(loaded));

      await waitFor(() => expect(blank()).toBeChecked());
      expect(collision()).toBeDisabled();
    });

    it("refuses a template chosen before the runner was known to be missing", async () => {
      previewTemplate.mockResolvedValue({ data: { scripts_to_create: [{ name: "Checks" }] } });
      resetFeatures();
      const onSubmit = renderCreate();
      act(() => templatesQuery.set(loaded));
      expect(collision()).toBeChecked();

      setFeatureUnavailable("metric_script_runner", "Docker Compose only.");
      act(() => templatesQuery.set({}));

      const create = screen.getByRole("button", { name: "Create dashboard" });
      expect(create).toBeDisabled();
      fireEvent.submit(create.closest("form")!);
      expect(onSubmit).not.toHaveBeenCalled();
      expect(await screen.findByRole("note")).toBeInTheDocument();
    });
  });

  it("falls back to an explicit blank start when templates fail to load", () => {
    const onSubmit = renderCreate();
    act(() =>
      templatesQuery.set({
        isLoading: false,
        isError: true,
        error: { response: { data: { detail: "Template service unavailable" } } },
      }),
    );

    expect(screen.getByRole("alert")).toHaveTextContent("Template service unavailable");
    expect(screen.getByRole("radio", { name: /Blank dashboard/ })).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "try again" }));
    expect(templatesQuery.state.refetch).toHaveBeenCalledTimes(1);

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Manual" } });
    fireEvent.click(screen.getByRole("button", { name: "Create dashboard" }));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ name: "Manual", template_id: null });
  });

  it("explains when no template exists", () => {
    renderCreate();
    act(() => templatesQuery.set({ data: { data: { templates: [] } }, isLoading: false }));

    expect(screen.getByText("No templates are available in this project")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Blank dashboard/ })).toBeChecked();
  });

  it("keeps the description behind a disclosure that submits its text", () => {
    const onSubmit = renderCreate();
    act(() => templatesQuery.set({ data: { data: { templates: [COLLISION] } }, isLoading: false }));

    const disclosure = screen.getByText("Add a description").closest("details");
    expect(disclosure).not.toHaveAttribute("open");
    fireEvent.click(screen.getByText("Add a description"));
    fireEvent.change(screen.getByLabelText("Description"), {
      target: { value: "Weekly collision review" },
    });
    fireEvent.click(screen.getByRole("radio", { name: /Shared with project/ }));
    fireEvent.click(screen.getByRole("button", { name: "Create dashboard" }));

    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      description: "Weekly collision review",
      visibility: "project",
    });
  });
});

describe("DashboardFormDialog (edit)", () => {
  afterEach(() => {
    cleanup();
  });

  it("shows the saved values without the template step", () => {
    const onSubmit = vi.fn();
    render(
      <DashboardFormDialog
        open
        mode="edit"
        initial={{
          name: "Board",
          description: "Notes",
          visibility: "project",
          chip_id: "chip-old",
        }}
        pending={false}
        error={null}
        onOpenChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );

    expect(screen.queryByText("Start from")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Description")).toHaveValue("Notes");
    expect(screen.getByLabelText("Default chip")).toHaveValue("chip-old");
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
    expect(onSubmit).toHaveBeenCalledWith({
      name: "Board",
      description: "Notes",
      visibility: "project",
      chip_id: "chip-old",
    });
  });
});
