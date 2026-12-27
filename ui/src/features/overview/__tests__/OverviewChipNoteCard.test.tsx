import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { OverviewChipNoteCard } from "@/features/overview/OverviewChipNoteCard";
import { expectNoA11yViolations } from "@/test/a11y";

const mutations = vi.hoisted(() => ({ upsert: vi.fn() }));

afterEach(cleanup);

vi.mock("@tanstack/react-query", () => ({
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}));

vi.mock("@/client/chip/chip", () => ({
  getGetChipNoteQueryKey: vi.fn(),
  getGetChipQueryKey: vi.fn(),
  getListChipsQueryKey: vi.fn(),
  useDeleteChipNote: () => ({ isPending: false, mutateAsync: vi.fn() }),
  useGetChipNote: () => ({ data: { data: null }, isLoading: false }),
  useUpsertChipNote: () => ({ isPending: false, mutateAsync: mutations.upsert }),
}));

vi.mock("@/components/ui/MarkdownEditor", () => ({
  MarkdownEditor: ({ value, onChange }: { value: string; onChange: (value: string) => void }) => (
    <textarea
      aria-label="Note"
      data-testid="markdown-editor"
      value={value}
      onChange={(event) => onChange(event.target.value)}
    />
  ),
}));

describe("OverviewChipNoteCard", () => {
  it("keeps an empty note compact until the user chooses to edit", () => {
    render(<OverviewChipNoteCard chipId="chip-1" />);

    expect(screen.queryByTestId("markdown-editor")).toBeNull();
    expect(screen.getByRole("button", { name: "Add note" })).not.toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Add note" }));

    expect(screen.getByTestId("markdown-editor")).not.toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByTestId("markdown-editor")).toBeNull();
  });
});

describe("OverviewChipNoteCard save failure", () => {
  it("shows why a refused note was not saved and keeps the draft", async () => {
    mutations.upsert.mockRejectedValueOnce(
      Object.assign(new Error("refused"), {
        response: { status: 403, data: { detail: "Read-only demo mode" } },
      }),
    );
    render(<OverviewChipNoteCard chipId="chip-1" />);
    fireEvent.click(screen.getByRole("button", { name: "Add note" }));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "hello" } });

    // An unhandled rejection would fail the test run.
    fireEvent.click(screen.getByRole("button", { name: "Save note" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Read-only demo mode");
    expect(screen.getByRole("textbox")).toHaveValue("hello");
    await expectNoA11yViolations();

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
