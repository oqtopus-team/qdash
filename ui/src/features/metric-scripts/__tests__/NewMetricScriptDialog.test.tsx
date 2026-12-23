import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { NewMetricScriptDialog } from "@/features/metric-scripts/NewMetricScriptDialog";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

const mocks = vi.hoisted(() => ({
  mutate: vi.fn(),
  success: vi.fn(),
  templates: [] as { template_id: string; name: string; description: string; source: string }[],
  isPending: false,
  isLoading: false,
}));

vi.mock("@/client/metric-script/metric-script", () => ({
  getListMetricScriptsQueryKey: () => ["/metric-scripts"],
  useCreateMetricScript: () => ({ mutate: mocks.mutate, isPending: mocks.isPending }),
  useListMetricScriptTemplates: () => ({
    data: mocks.isLoading ? undefined : { data: { templates: mocks.templates } },
    isLoading: mocks.isLoading,
  }),
}));

vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({ success: mocks.success }) }));

/** Render the dialog with its query client and router. */
function renderDialog() {
  const onOpenChange = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    onOpenChange,
    client,
    ...renderWithRouter(
      <QueryClientProvider client={client}>
        <NewMetricScriptDialog open onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    ),
  };
}

describe("NewMetricScriptDialog", () => {
  beforeEach(() => {
    mocks.templates = [
      {
        template_id: "zx90_median",
        name: "Median ZX90 fidelity",
        description: "Median observations",
        source: "",
      },
    ];
    mocks.isPending = false;
    mocks.isLoading = false;
  });

  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
    mocks.templates = [];
    mocks.isPending = false;
    mocks.isLoading = false;
  });

  it("is accessible and selects blank and private by default", async () => {
    renderDialog();
    expect(screen.getByRole("dialog", { name: "New metric script" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Blank script/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /Private/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /Median ZX90 fidelity/ })).not.toBeChecked();
    await expectNoA11yViolations();
  });

  it("refuses a blank name and associates the error", async () => {
    renderDialog();
    const name = screen.getByLabelText("Name");
    fireEvent.change(name, { target: { value: "   " } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    const error = await screen.findByText("Enter a script name.");
    expect(mocks.mutate).not.toHaveBeenCalled();
    expect(name).toHaveAttribute("aria-invalid", "true");
    expect(name).toHaveAttribute("aria-describedby", error.id);
    await expectNoA11yViolations();
  });

  it("refuses a name longer than the API limit", async () => {
    renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "x".repeat(121) } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    expect(await screen.findByText("Use at most 120 characters.")).toBeInTheDocument();
    expect(mocks.mutate).not.toHaveBeenCalled();
  });

  it("submits normalized values with blank starter source", async () => {
    renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "  ZX90 " } });
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: " median " } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(mocks.mutate.mock.calls[0][0]).toEqual({
      data: {
        name: "ZX90",
        description: "median",
        visibility: "private",
        source: expect.stringContaining("from qdash_metrics import metric"),
      },
    });
  });

  it("submits the selected template and project visibility", async () => {
    renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "ZX90" } });
    fireEvent.click(screen.getByRole("radio", { name: /Median ZX90 fidelity/ }));
    fireEvent.click(screen.getByRole("radio", { name: /Shared with project/ }));
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(mocks.mutate.mock.calls[0][0].data).toEqual({
      name: "ZX90",
      description: "",
      visibility: "project",
      template_id: "zx90_median",
    });
  });

  it("returns to a blank script after choosing a template", async () => {
    renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Script" } });
    fireEvent.click(screen.getByRole("radio", { name: /Median ZX90 fidelity/ }));
    const blank = screen.getByRole("radio", { name: /Blank script/ });
    fireEvent.click(blank);
    expect(blank).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(mocks.mutate.mock.calls[0][0].data).toEqual({
      name: "Script",
      description: "",
      visibility: "private",
      source: expect.stringContaining("from qdash_metrics import metric"),
    });
  });

  it("clears an API error when a valid submission is retried", async () => {
    mocks.mutate.mockImplementationOnce(
      (_variables: unknown, options: { onError: (error: unknown) => void }) =>
        options.onError({ response: { status: 409, data: { detail: "Script already exists" } } }),
    );
    renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Script" } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Script already exists");
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });

  it("retains the name and displays an API error separately", async () => {
    mocks.mutate.mockImplementation(
      (_variables: unknown, options: { onError: (error: unknown) => void }) =>
        options.onError({ response: { status: 409, data: { detail: "Script already exists" } } }),
    );
    renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "ZX90" } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Script already exists");
    expect(screen.getByLabelText("Name")).toHaveValue("ZX90");
    expect(screen.queryByText("Enter a script name.")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toHaveAttribute("aria-invalid", "false");
  });

  it("closes and navigates after success", async () => {
    mocks.mutate.mockImplementation(
      (
        _variables: unknown,
        options: { onSuccess: (response: { data: { script_id: string } }) => void },
      ) => options.onSuccess({ data: { script_id: "ms_new" } }),
    );
    const { onOpenChange, navigate, client } = renderDialog();
    const invalidateQueries = vi.spyOn(client, "invalidateQueries");
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "ZX90" } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(mocks.success).toHaveBeenCalledWith("Script created");
    expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ["/metric-scripts"] });
    expect(navigate).toHaveBeenCalledWith(
      expect.objectContaining({ href: "/dashboards/scripts/ms_new" }),
    );
  });

  it("submits the current selection after a template disappears", async () => {
    mocks.templates = [
      { template_id: "a", name: "Template A", description: "", source: "" },
      { template_id: "b", name: "Template B", description: "", source: "" },
    ];
    const { rerender, client, onOpenChange } = renderDialog();
    fireEvent.click(screen.getByRole("radio", { name: /Template B/ }));
    mocks.templates = mocks.templates.slice(0, 1);
    rerender(
      <QueryClientProvider client={client}>
        <NewMetricScriptDialog open onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole("radio", { name: /Template A/ }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Script" } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(mocks.mutate.mock.calls[0][0].data.template_id).toBe("a");
  });

  it("accepts maximum lengths and trims surrounding spaces before validating", async () => {
    renderDialog();
    const name = "x".repeat(120);
    const description = "d".repeat(2000);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: name } });
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: description } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(mocks.mutate.mock.calls[0][0].data).toMatchObject({ name, description });
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: ` ${name} ` } });
    fireEvent.change(screen.getByLabelText("Description"), {
      target: { value: ` ${description} ` },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(2));
    expect(mocks.mutate.mock.calls[1][0].data).toMatchObject({ name, description });
  });

  it("refuses an overlong description and associates the error", async () => {
    renderDialog();
    const description = screen.getByLabelText("Description");
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Script" } });
    fireEvent.change(description, { target: { value: "x".repeat(2001) } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    const error = await screen.findByText("Use at most 2000 characters.");
    expect(mocks.mutate).not.toHaveBeenCalled();
    expect(description).toHaveAttribute("aria-invalid", "true");
    expect(description).toHaveAttribute("aria-describedby", error.id);
  });

  it("clears a previous API error on an invalid submission", async () => {
    mocks.mutate.mockImplementation(
      (_variables: unknown, options: { onError: (error: unknown) => void }) =>
        options.onError({ response: { status: 409, data: { detail: "Script already exists" } } }),
    );
    renderDialog();
    const name = screen.getByLabelText("Name");
    fireEvent.change(name, { target: { value: "Script" } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    fireEvent.change(name, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    expect(await screen.findByText("Enter a script name.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(mocks.mutate).toHaveBeenCalledTimes(1);
  });

  it("preserves selections when templates arrive", async () => {
    mocks.templates = [];
    mocks.isLoading = true;
    const { rerender, client, onOpenChange } = renderDialog();
    expect(screen.getByText("Loading templates")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: /Shared with project/ }));
    mocks.templates = [{ template_id: "a", name: "Template A", description: "", source: "" }];
    mocks.isLoading = false;
    rerender(
      <QueryClientProvider client={client}>
        <NewMetricScriptDialog open onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    );
    expect(screen.getByRole("radio", { name: /Blank script/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /Shared with project/ })).toBeChecked();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Script" } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(mocks.mutate.mock.calls[0][0].data).toEqual({
      name: "Script",
      description: "",
      visibility: "project",
      source: expect.stringContaining("from qdash_metrics import metric"),
    });
  });

  it("disables both actions while creation is pending", () => {
    mocks.isPending = true;
    renderDialog();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Create script" })).toBeDisabled();
  });
});
