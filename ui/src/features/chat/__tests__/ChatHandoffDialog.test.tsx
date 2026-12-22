import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";
import { expectNoA11yViolations } from "@/test/a11y";
import { ChatHandoffDialog } from "../ChatHandoffDialog";

afterEach(cleanup);

function Reopenable({ onHandoff }: { onHandoff: (goal: string | undefined) => Promise<void> }) {
  const [open, setOpen] = useState(true);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Reopen
      </button>
      <ChatHandoffDialog open={open} onOpenChange={setOpen} onHandoff={onHandoff} />
    </>
  );
}

describe("ChatHandoffDialog", () => {
  it("sends the trimmed goal, or none, to write the brief", async () => {
    const onHandoff = vi.fn().mockResolvedValue(undefined);
    render(<ChatHandoffDialog open onOpenChange={vi.fn()} onHandoff={onHandoff} />);

    expect(screen.getByRole("dialog", { name: "Continue in a new chat" })).toBeInTheDocument();
    await expectNoA11yViolations();
    fireEvent.change(screen.getByLabelText("What should the new chat focus on?"), {
      target: { value: "  fit the T1 trend  " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Start new chat" }));
    await waitFor(() => expect(onHandoff).toHaveBeenCalledWith("fit the T1 trend"));

    fireEvent.click(screen.getByRole("button", { name: "Start new chat" }));
    await waitFor(() => expect(onHandoff).toHaveBeenLastCalledWith(undefined));
  });

  it("shows why the brief could not be written and keeps the dialog open", async () => {
    const onOpenChange = vi.fn();
    const onHandoff = vi.fn().mockRejectedValue(new Error("The chat has nothing to hand off yet."));
    render(<ChatHandoffDialog open onOpenChange={onOpenChange} onHandoff={onHandoff} />);

    fireEvent.click(screen.getByRole("button", { name: "Start new chat" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The chat has nothing to hand off yet.",
    );
    expect(onOpenChange).not.toHaveBeenCalled();
    await expectNoA11yViolations();
  });

  it("refuses a goal longer than the API accepts", async () => {
    const onHandoff = vi.fn();
    render(<ChatHandoffDialog open onOpenChange={vi.fn()} onHandoff={onHandoff} />);

    fireEvent.change(screen.getByLabelText("What should the new chat focus on?"), {
      target: { value: "x".repeat(2001) },
    });
    fireEvent.click(screen.getByRole("button", { name: "Start new chat" }));
    expect(await screen.findByText("Keep it under 2000 characters.")).toBeInTheDocument();
    expect(onHandoff).not.toHaveBeenCalled();
  });

  it.each([
    ["Cancel", () => fireEvent.click(screen.getByRole("button", { name: "Cancel" }))],
    ["Escape", () => fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" })],
  ])("reopens without the goal or error left from before a close by %s", async (_how, close) => {
    const onHandoff = vi.fn().mockRejectedValue(new Error("The model could not write the brief."));
    render(<Reopenable onHandoff={onHandoff} />);

    fireEvent.change(screen.getByLabelText("What should the new chat focus on?"), {
      target: { value: "fit the T1 trend" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Start new chat" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();

    close();
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Reopen" }));

    expect(await screen.findByLabelText("What should the new chat focus on?")).toHaveValue("");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("counts the goal's length in characters as the API does, an emoji once", async () => {
    const onHandoff = vi.fn().mockResolvedValue(undefined);
    render(<ChatHandoffDialog open onOpenChange={vi.fn()} onHandoff={onHandoff} />);

    const goal = "\u{1F600}".repeat(2000);
    fireEvent.change(screen.getByLabelText("What should the new chat focus on?"), {
      target: { value: goal },
    });
    fireEvent.click(screen.getByRole("button", { name: "Start new chat" }));
    await waitFor(() => expect(onHandoff).toHaveBeenCalledWith(goal));
  });
});
