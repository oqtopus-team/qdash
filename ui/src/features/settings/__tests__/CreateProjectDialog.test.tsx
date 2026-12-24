import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { CreateProjectDialog } from "@/features/settings/CreateProjectDialog";
import { expectNoA11yViolations } from "@/test/a11y";

function renderDialog(props: Partial<React.ComponentProps<typeof CreateProjectDialog>> = {}) {
  const onCreate = vi.fn().mockResolvedValue(undefined);
  render(<CreateProjectDialog open onOpenChange={vi.fn()} onCreate={onCreate} {...props} />);
  return { onCreate: (props.onCreate as typeof onCreate | undefined) ?? onCreate };
}

describe("CreateProjectDialog", () => {
  afterEach(cleanup);

  it("is an accessible dialog with a labelled form", async () => {
    renderDialog();

    expect(screen.getByRole("dialog", { name: "New project" })).toBeTruthy();
    expect(screen.getByLabelText("Name")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("refuses a blank name and links the error to the field", async () => {
    const { onCreate } = renderDialog();
    const name = screen.getByLabelText("Name");

    fireEvent.change(name, { target: { value: "   " } });
    fireEvent.click(screen.getByRole("button", { name: "Create project" }));

    const error = await screen.findByText("Enter a project name.");
    expect(name.getAttribute("aria-invalid")).toBe("true");
    expect(name.getAttribute("aria-describedby")).toBe(error.id);
    expect(onCreate).not.toHaveBeenCalled();
    await expectNoA11yViolations();
  });

  it("refuses a name longer than the API allows", async () => {
    const { onCreate } = renderDialog();

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "x".repeat(101) } });
    fireEvent.click(screen.getByRole("button", { name: "Create project" }));

    expect(await screen.findByText("Use at most 100 characters.")).toBeTruthy();
    expect(onCreate).not.toHaveBeenCalled();
  });

  it("submits the trimmed name and description", async () => {
    const { onCreate } = renderDialog();

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "  Benchmarks " } });
    fireEvent.change(screen.getByLabelText(/Description/), {
      target: { value: " RB sweeps " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create project" }));

    await waitFor(() =>
      expect(onCreate).toHaveBeenCalledWith({ name: "Benchmarks", description: "RB sweeps" }),
    );
  });

  it("keeps the values and shows the API error when creation fails", async () => {
    const onCreate = vi.fn().mockRejectedValue(new Error("forbidden"));
    renderDialog({ onCreate, error: "You are not allowed to create projects." });

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Mine" } });
    fireEvent.click(screen.getByRole("button", { name: "Create project" }));

    await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("alert").textContent).toContain("not allowed");
    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Mine");
  });
});
