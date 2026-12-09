import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import type { ChipResponse } from "@/schemas";

import { ChipManageModal } from "../ChipManageModal";

const updateMutateAsync = vi.fn();
let chipData: ChipResponse | undefined;

vi.mock("@/client/chip/chip", () => ({
  getGetChipDeletionImpactQueryOptions: (chipId: string) => ({
    queryKey: ["chip-deletion-impact", chipId],
  }),
  getGetChipQueryKey: (chipId: string) => ["chip", chipId],
  getListChipsQueryKey: () => ["chips"],
  useGetChip: () => ({ data: chipData ? { data: chipData } : undefined }),
  useGetChipDeletionImpact: () => ({ data: undefined, refetch: vi.fn() }),
  useUpdateChip: () => ({ mutateAsync: updateMutateAsync, isPending: false }),
  useDeleteChip: () => ({ mutateAsync: vi.fn(), isPending: false, error: null }),
}));

const baseChip: ChipResponse = {
  chip_id: "chip-1",
  size: 64,
  topology_id: "square-lattice-mux-64",
  activity_status: "active",
  note: { content: "Batch A" },
} as ChipResponse;

/** Renders the modal inside a fresh query client. */
function renderModal(chipId = "chip-1") {
  const queryClient = new QueryClient();
  const view = render(
    <QueryClientProvider client={queryClient}>
      <ChipManageModal chipId={chipId} onClose={vi.fn()} />
    </QueryClientProvider>,
  );
  return {
    rerender: (nextChipId: string) =>
      view.rerender(
        <QueryClientProvider client={queryClient}>
          <ChipManageModal chipId={nextChipId} onClose={vi.fn()} />
        </QueryClientProvider>,
      ),
  };
}

/** Submits the settings through the visible save button. */
const save = () => fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

describe("ChipManageModal settings form", () => {
  beforeEach(() => {
    chipData = { ...baseChip };
    updateMutateAsync.mockResolvedValue({ data: {} });
  });

  afterEach(() => {
    cleanup();
    updateMutateAsync.mockReset();
  });

  it("loads the stored chip values into the form", () => {
    renderModal();

    expect((screen.getByLabelText("Topology ID") as HTMLInputElement).value).toBe(
      "square-lattice-mux-64",
    );
    expect((screen.getByLabelText("Activity status") as HTMLSelectElement).value).toBe("active");
    expect((screen.getByLabelText("Note") as HTMLTextAreaElement).value).toBe("Batch A");
  });

  it("associates the note with its last editor hint", () => {
    chipData = { ...baseChip, note: { content: "Batch A", updated_by: "alice" } } as ChipResponse;
    renderModal();

    const note = screen.getByLabelText("Note");
    expect(note.getAttribute("aria-describedby")?.split(" ")).toContain("chip-manage-note-hint");
    expect(document.getElementById("chip-manage-note-hint")?.textContent).toContain(
      "Last edited by alice",
    );
  });

  it("submits normalized values and maps them to UpdateChipRequest", async () => {
    renderModal();

    fireEvent.change(screen.getByLabelText("Topology ID"), { target: { value: "   " } });
    fireEvent.change(screen.getByLabelText("Activity status"), {
      target: { value: "inactive" },
    });
    fireEvent.change(screen.getByLabelText("Note"), { target: { value: "Batch B" } });
    save();

    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1));
    expect(updateMutateAsync).toHaveBeenCalledWith({
      chipId: "chip-1",
      data: { topology_id: null, activity_status: "inactive", note: "Batch B" },
    });
  });

  it("trims a non-empty topology ID", async () => {
    renderModal();

    fireEvent.change(screen.getByLabelText("Topology ID"), {
      target: { value: "  square-lattice-mux-16  " },
    });
    save();

    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1));
    expect(updateMutateAsync.mock.calls[0][0].data.topology_id).toBe("square-lattice-mux-16");
  });

  it("shows a field error for a note that is too long and does not submit", async () => {
    renderModal();
    const note = screen.getByLabelText("Note");

    fireEvent.change(note, { target: { value: "x".repeat(5001) } });
    save();

    const error = await screen.findByText("Note must be 5000 characters or fewer");
    expect(note.getAttribute("aria-invalid")).toBe("true");
    expect(note.getAttribute("aria-describedby")?.split(" ")).toContain(error.id);
    expect(updateMutateAsync).not.toHaveBeenCalled();
  });

  it("shows a field error for an invalid activity status and does not submit", async () => {
    renderModal();
    const select = screen.getByLabelText("Activity status") as HTMLSelectElement;

    const option = document.createElement("option");
    option.textContent = "Retired";
    option.value = "retired";
    select.append(option);
    fireEvent.change(select, { target: { value: "retired" } });
    save();

    const error = await screen.findByText("Select an activity status");
    expect(select.getAttribute("aria-invalid")).toBe("true");
    expect(select.getAttribute("aria-describedby")?.split(" ")).toContain(error.id);
    expect(updateMutateAsync).not.toHaveBeenCalled();
  });

  it("shows an API failure as a separate server error", async () => {
    updateMutateAsync.mockRejectedValue(new Error("boom"));
    renderModal();

    save();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe("boom");
    expect(screen.getByLabelText("Note").getAttribute("aria-invalid")).toBe("false");
  });

  it("resets the form when the chip changes", async () => {
    const { rerender } = renderModal();
    fireEvent.change(screen.getByLabelText("Note"), { target: { value: "Unsaved edit" } });

    chipData = {
      ...baseChip,
      chip_id: "chip-2",
      topology_id: null,
      activity_status: "inactive",
      note: { content: "Other chip" },
    } as ChipResponse;
    rerender("chip-2");

    await waitFor(() =>
      expect((screen.getByLabelText("Note") as HTMLTextAreaElement).value).toBe("Other chip"),
    );
    expect((screen.getByLabelText("Topology ID") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Activity status") as HTMLSelectElement).value).toBe("inactive");
  });

  it("clears a previous chip's server error when the chip changes", async () => {
    updateMutateAsync.mockRejectedValue(new Error("boom"));
    const { rerender } = renderModal();

    save();
    expect((await screen.findByRole("alert")).textContent).toBe("boom");

    chipData = { ...baseChip, chip_id: "chip-2", note: { content: "Other chip" } } as ChipResponse;
    rerender("chip-2");

    await waitFor(() =>
      expect((screen.getByLabelText("Note") as HTMLTextAreaElement).value).toBe("Other chip"),
    );
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("discards a save failure that settles after another chip was opened", async () => {
    let rejectSave: (reason: unknown) => void = () => {};
    updateMutateAsync.mockImplementation(
      () =>
        new Promise((_, reject) => {
          rejectSave = reject;
        }),
    );
    const { rerender } = renderModal();

    save();
    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1));

    chipData = { ...baseChip, chip_id: "chip-2", note: { content: "Other chip" } } as ChipResponse;
    rerender("chip-2");
    await waitFor(() =>
      expect((screen.getByLabelText("Note") as HTMLTextAreaElement).value).toBe("Other chip"),
    );

    await act(async () => {
      rejectSave(new Error("boom"));
    });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("discards a save failure after switching away and back", async () => {
    let rejectSave: (reason: unknown) => void = () => {};
    updateMutateAsync.mockImplementation(
      () =>
        new Promise((_, reject) => {
          rejectSave = reject;
        }),
    );
    const { rerender } = renderModal();

    save();
    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1));

    chipData = { ...baseChip, chip_id: "chip-2", note: { content: "Other chip" } } as ChipResponse;
    rerender("chip-2");
    await waitFor(() =>
      expect((screen.getByLabelText("Note") as HTMLTextAreaElement).value).toBe("Other chip"),
    );

    chipData = { ...baseChip };
    rerender("chip-1");
    await waitFor(() =>
      expect((screen.getByLabelText("Note") as HTMLTextAreaElement).value).toBe("Batch A"),
    );

    await act(async () => {
      rejectSave(new Error("boom"));
    });
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
