import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";
import { UserMessage } from "../ChatMessages";

afterEach(cleanup);

const message = { role: "user" as const, content: "Plot T1 of Q12" };

describe("UserMessage edit", () => {
  it("keeps an open edit unsendable while the chat cannot start a turn, then sends it", () => {
    const onEdit = vi.fn();
    const { rerender } = render(<UserMessage message={message} canEdit onEdit={onEdit} />);

    fireEvent.click(screen.getByRole("button", { name: "Edit message" }));
    const box = screen.getByRole("textbox", { name: "Edit message" });
    fireEvent.change(box, { target: { value: "Plot T2 of Q12" } });

    // A compaction starts while the edit is open.
    rerender(<UserMessage message={message} canEdit={false} onEdit={onEdit} />);
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onEdit).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox", { name: "Edit message" })).toHaveValue("Plot T2 of Q12");

    rerender(<UserMessage message={message} canEdit onEdit={onEdit} />);
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Edit message" }), { key: "Enter" });
    expect(onEdit).toHaveBeenCalledWith("Plot T2 of Q12");
  });
});
