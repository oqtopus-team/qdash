import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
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
  hasData: true,
}));

vi.mock("@/client/metric-script/metric-script", () => ({
  getListMetricScriptsQueryKey: () => ["/metric-scripts"],
  useCreateMetricScript: () => ({ mutate: mocks.mutate, isPending: mocks.isPending }),
  useListMetricScriptTemplates: () => ({
    data: mocks.isLoading || !mocks.hasData ? undefined : { data: { templates: mocks.templates } },
    isLoading: mocks.isLoading,
  }),
}));

vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({ success: mocks.success }) }));

interface MutationOptions {
  onSuccess: (response: { data: { script_id: string } }) => void;
  onError: (error: unknown) => void;
  onSettled?: () => void;
}

/** Invoke mutation callbacks in the same order as the query client. */
function settleMutation(options: MutationOptions, outcome: "success" | "error") {
  if (outcome === "success") {
    options.onSuccess({ data: { script_id: "ms_new" } });
  } else {
    options.onError({ response: { status: 409, data: { detail: "Script already exists" } } });
  }
  options.onSettled?.();
}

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
    mocks.hasData = true;
  });

  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
    mocks.templates = [];
    mocks.isPending = false;
    mocks.isLoading = false;
    mocks.hasData = true;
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

  it("blocks duplicate submissions until the request settles", async () => {
    const { rerender, client, onOpenChange } = renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Script" } });
    const form = screen.getByRole("button", { name: "Create script" }).closest("form");
    if (!form) throw new Error("Form not found");
    await act(async () => {
      fireEvent.submit(form);
      fireEvent.submit(form);
    });
    expect(mocks.mutate).toHaveBeenCalledTimes(1);
    rerender(
      <QueryClientProvider client={client}>
        <NewMetricScriptDialog open onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    );
    await act(async () => fireEvent.submit(form));
    expect(mocks.mutate).toHaveBeenCalledTimes(1);
  });

  it("blocks another submission after success while the form remains mounted", async () => {
    mocks.mutate.mockImplementationOnce((_variables: unknown, options: MutationOptions) =>
      settleMutation(options, "success"),
    );
    renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Script" } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Create script" })));
    expect(mocks.mutate).toHaveBeenCalledTimes(1);
  });

  it("blocks an in-flight request and allows retry after it fails", async () => {
    renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Script" } });
    const form = screen.getByRole("button", { name: "Create script" }).closest("form");
    if (!form) throw new Error("Form not found");
    await act(async () => fireEvent.submit(form));
    expect(mocks.mutate).toHaveBeenCalledTimes(1);
    const options: MutationOptions = mocks.mutate.mock.calls[0][1];
    await act(async () => fireEvent.submit(form));
    expect(mocks.mutate).toHaveBeenCalledTimes(1);
    act(() => settleMutation(options, "error"));
    expect(screen.getByRole("alert")).toHaveTextContent("Script already exists");
    await act(async () => fireEvent.submit(form));
    expect(mocks.mutate).toHaveBeenCalledTimes(2);
  });

  it("clears an API error when a valid submission is retried", async () => {
    mocks.mutate.mockImplementationOnce((_variables: unknown, options: MutationOptions) =>
      settleMutation(options, "error"),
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
    mocks.mutate.mockImplementation((_variables: unknown, options: MutationOptions) =>
      settleMutation(options, "error"),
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
    mocks.mutate.mockImplementation((_variables: unknown, options: MutationOptions) =>
      settleMutation(options, "success"),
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

  it("blocks submission when the selected template disappears without reselection", async () => {
    const { rerender, client, onOpenChange } = renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Keep this name" } });
    fireEvent.click(screen.getByRole("radio", { name: /Median ZX90 fidelity/ }));
    mocks.templates = [];
    rerender(
      <QueryClientProvider client={client}>
        <NewMetricScriptDialog open onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    );
    const message = screen.getByRole("alert");
    expect(message).toHaveTextContent(
      "The selected template is no longer available. Choose another starting point.",
    );
    expect(screen.getByRole("group", { name: "Start from" })).toHaveAccessibleDescription(
      message.textContent ?? "",
    );
    expect(screen.getByLabelText("Name")).toHaveValue("Keep this name");
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Create script" })));
    expect(mocks.mutate).not.toHaveBeenCalled();
    expect(screen.getByRole("radio", { name: /Blank script/ })).toHaveFocus();
    expect(screen.getByRole("radio", { name: /Blank script/ })).not.toBeChecked();
    await expectNoA11yViolations();
    fireEvent.click(screen.getByRole("radio", { name: /Blank script/ }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(mocks.mutate.mock.calls[0][0].data).toEqual({
      name: "Keep this name",
      description: "",
      visibility: "private",
      source: expect.stringContaining("from qdash_metrics import metric"),
    });
  });

  it("blocks a removed selection even when another template remains", async () => {
    mocks.templates.push({
      template_id: "other",
      name: "Other template",
      description: "",
      source: "",
    });
    const { rerender, client, onOpenChange } = renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Script" } });
    fireEvent.click(screen.getByRole("radio", { name: /Median ZX90 fidelity/ }));
    mocks.templates = mocks.templates.filter((template) => template.template_id === "other");
    rerender(
      <QueryClientProvider client={client}>
        <NewMetricScriptDialog open onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    );
    expect(screen.getByRole("alert")).toHaveTextContent(
      "The selected template is no longer available.",
    );
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Create script" })));
    expect(mocks.mutate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("radio", { name: /Other template/ }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(mocks.mutate.mock.calls[0][0].data).toEqual({
      name: "Script",
      description: "",
      visibility: "private",
      template_id: "other",
    });
  });

  it("blocks an unknown selection when templates could not be loaded", async () => {
    const { rerender, client, onOpenChange } = renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Script" } });
    fireEvent.click(screen.getByRole("radio", { name: /Median ZX90 fidelity/ }));
    mocks.hasData = false;
    rerender(
      <QueryClientProvider client={client}>
        <NewMetricScriptDialog open onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    );
    const message = screen.getByRole("alert");
    expect(message).toHaveTextContent(
      "The templates could not be loaded. Choose Blank script to continue.",
    );
    expect(screen.getByRole("group", { name: "Start from" })).toHaveAccessibleDescription(
      message.textContent ?? "",
    );
    expect(
      screen.queryByText(/The selected template is no longer available/),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create script" })).toBeEnabled();
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Create script" })));
    expect(mocks.mutate).not.toHaveBeenCalled();
    const blank = screen.getByRole("radio", { name: /Blank script/ });
    expect(blank).toHaveFocus();
    expect(blank).not.toBeChecked();
    fireEvent.click(blank);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(mocks.mutate.mock.calls[0][0].data).toEqual({
      name: "Script",
      description: "",
      visibility: "private",
      source: expect.stringContaining("from qdash_metrics import metric"),
    });
  });

  it("clears an API error when submission is blocked by an unavailable template", async () => {
    mocks.mutate.mockImplementationOnce((_variables: unknown, options: MutationOptions) =>
      settleMutation(options, "error"),
    );
    const { rerender, client, onOpenChange } = renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Script" } });
    fireEvent.click(screen.getByRole("radio", { name: /Median ZX90 fidelity/ }));
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    expect(await screen.findByText("Script already exists")).toBeInTheDocument();
    mocks.templates = [];
    rerender(
      <QueryClientProvider client={client}>
        <NewMetricScriptDialog open onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() =>
      expect(screen.queryByText("Script already exists")).not.toBeInTheDocument(),
    );
    expect(screen.getByRole("alert")).toHaveTextContent(
      "The selected template is no longer available.",
    );
    expect(mocks.mutate).toHaveBeenCalledTimes(1);
  });

  it("waits for the selected template while the list reloads", async () => {
    const { rerender, client, onOpenChange } = renderDialog();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Script" } });
    fireEvent.click(screen.getByRole("radio", { name: /Median ZX90 fidelity/ }));
    mocks.isLoading = true;
    rerender(
      <QueryClientProvider client={client}>
        <NewMetricScriptDialog open onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    );
    expect(screen.getByText("Loading templates")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create script" })).toBeDisabled();
    const form = screen.getByRole("button", { name: "Create script" }).closest("form");
    if (!form) throw new Error("Form not found");
    await act(async () => fireEvent.submit(form));
    expect(mocks.mutate).not.toHaveBeenCalled();
    mocks.isLoading = false;
    rerender(
      <QueryClientProvider client={client}>
        <NewMetricScriptDialog open onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    );
    expect(screen.getByRole("radio", { name: /Median ZX90 fidelity/ })).toBeChecked();
    expect(screen.getByRole("button", { name: "Create script" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(mocks.mutate.mock.calls[0][0].data).toEqual({
      name: "Script",
      description: "",
      visibility: "private",
      template_id: "zx90_median",
    });
  });

  it("accepts values at the maximum lengths", async () => {
    renderDialog();
    const name = "x".repeat(120);
    const description = "d".repeat(2000);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: name } });
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: description } });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(mocks.mutate.mock.calls[0][0].data).toMatchObject({ name, description });
  });

  it("trims surrounding spaces before validating maximum lengths", async () => {
    renderDialog();
    const name = "x".repeat(120);
    const description = "d".repeat(2000);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: ` ${name} ` } });
    fireEvent.change(screen.getByLabelText("Description"), {
      target: { value: ` ${description} ` },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create script" }));
    await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));
    expect(mocks.mutate.mock.calls[0][0].data).toMatchObject({ name, description });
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
    mocks.mutate.mockImplementation((_variables: unknown, options: MutationOptions) =>
      settleMutation(options, "error"),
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
    expect(screen.getByRole("button", { name: "Create script" })).toBeEnabled();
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
