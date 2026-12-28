import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { renderWithRouter } from "@/test/router";
import { resetFeatures, setFeatureUnavailable } from "@/test/runtimeCapabilities";

import { ForumNewPage } from "../ForumNewPage";

const mocks = vi.hoisted(() => ({
  mutateAsync: vi.fn(),
  triggerAiReply: vi.fn(),
  invalidateQueries: vi.fn(),
  snapshot: vi.fn(),
}));

vi.mock("@/features/forum/ForumBlockEditor", () => ({
  /** Stand-in editor that reports changes and exposes the snapshot getter. */
  ForumBlockEditor: function MockEditor(props: {
    legacyMarkdown?: string;
    onChange: (blocks: Record<string, unknown>[], markdown: string) => void;
    snapshotRef?: { current: (() => Promise<unknown>) | null };
  }) {
    if (props.snapshotRef) props.snapshotRef.current = mocks.snapshot;
    return (
      <textarea
        aria-label="Content editor"
        defaultValue={props.legacyMarkdown}
        onChange={(event) => props.onChange([{ id: "b1" }], event.target.value)}
      />
    );
  },
}));

vi.mock("@tanstack/react-query", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tanstack/react-query")>()),
  useQueryClient: () => ({ invalidateQueries: mocks.invalidateQueries }),
}));

vi.mock(
  "@/contexts/RuntimeCapabilitiesContext",
  async () => (await import("@/test/runtimeCapabilities")).runtimeCapabilitiesMocks,
);

vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({ data: { data: { chips: [{ chip_id: "64Qv3" }] } } }),
}));
vi.mock("@/client/cooldown/cooldown", () => ({
  useListCooldowns: () => ({ data: undefined }),
}));
vi.mock("@/client/forum/forum", () => ({
  getListForumPostsQueryKey: () => ["forum-posts"],
  useCreateForumPost: () => ({
    mutateAsync: mocks.mutateAsync,
    isPending: false,
  }),
  useListForumCategories: () => ({ data: undefined }),
}));
vi.mock("@/client/projects/projects", () => ({
  useListProjectMembers: () => ({ data: undefined }),
}));
vi.mock("../ForumLabelSelector", () => ({
  ForumLabelPicker: ({ disabled }: { disabled?: boolean }) => (
    <div data-testid="label-picker" data-disabled={String(Boolean(disabled))} />
  ),
}));
vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({ user: { username: "alice" } }),
}));
vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ projectId: "p1" }),
}));
vi.mock("@/hooks/useForumAiReply", () => ({
  useForumAiReply: () => ({ triggerAiReply: mocks.triggerAiReply }),
}));
vi.mock("@/hooks/useForumLabels", () => ({
  useForumLabels: () => ({ labels: [] }),
}));
vi.mock("@/hooks/useImageUpload", () => ({
  useImageUpload: () => ({ uploadImage: vi.fn() }),
}));

/** The query string the page is opened with. */
let searchParams = new URLSearchParams();

function renderPage() {
  return renderWithRouter(<ForumNewPage />, { url: `/forum/new?${searchParams}` });
}

/** Clicks the Post button. */
function submit() {
  fireEvent.click(screen.getByRole("button", { name: "Post" }));
}

describe("ForumNewPage", () => {
  beforeEach(() => {
    searchParams = new URLSearchParams();
    mocks.snapshot.mockResolvedValue(undefined);
  });

  afterEach(() => {
    cleanup();
    resetFeatures();
    mocks.mutateAsync.mockReset();
    mocks.triggerAiReply.mockReset();
    mocks.invalidateQueries.mockReset();
    mocks.snapshot.mockReset();
  });

  it("shows an inline error for an empty title and does not submit", async () => {
    renderPage();
    fireEvent.change(await screen.findByLabelText("Content editor"), {
      target: { value: "hello" },
    });
    submit();

    const error = await screen.findByText("Title is required");
    const input = screen.getByLabelText("Thread title");
    expect(input.getAttribute("aria-invalid")).toBe("true");
    expect(input.getAttribute("aria-describedby")).toBe(error.id);
    expect(mocks.mutateAsync).not.toHaveBeenCalled();
  });

  it("shows an error when the content is empty", async () => {
    renderPage();
    fireEvent.change(screen.getByLabelText("Thread title"), {
      target: { value: "Title" },
    });
    submit();

    expect(await screen.findByText("Content is required")).toBeTruthy();
    expect(mocks.mutateAsync).not.toHaveBeenCalled();
  });

  it("rejects whitespace-only content", async () => {
    renderPage();
    fireEvent.change(screen.getByLabelText("Thread title"), { target: { value: "Title" } });
    fireEvent.change(await screen.findByLabelText("Content editor"), {
      target: { value: "   " },
    });
    submit();

    expect(await screen.findByText("Content is required")).toBeTruthy();
    expect(mocks.mutateAsync).not.toHaveBeenCalled();
  });

  it("disables the label picker while the thread is being created", async () => {
    searchParams = new URLSearchParams({ title: "T", content: "C" });
    mocks.mutateAsync.mockReturnValue(new Promise(() => {}));
    renderPage();
    expect(screen.getByTestId("label-picker").dataset.disabled).toBe("false");
    submit();

    await waitFor(() => expect(mocks.mutateAsync).toHaveBeenCalled());
    expect(screen.getByTestId("label-picker").dataset.disabled).toBe("true");
  });

  it("cancels non-composing Enter in the title", () => {
    searchParams = new URLSearchParams({ title: "T", content: "C" });
    mocks.mutateAsync.mockResolvedValue({ data: { id: "post-5" } });
    renderPage();
    const notCancelled = fireEvent.keyDown(screen.getByLabelText("Thread title"), {
      key: "Enter",
    });

    expect(notCancelled).toBe(false);
    expect(mocks.mutateAsync).not.toHaveBeenCalled();
  });

  it("does not cancel composing Enter in the title", () => {
    renderPage();
    const notCancelled = fireEvent.keyDown(screen.getByLabelText("Thread title"), {
      key: "Enter",
      isComposing: true,
    });

    expect(notCancelled).toBe(true);
    expect(mocks.mutateAsync).not.toHaveBeenCalled();
  });

  it("ignores repeated submissions while the editor snapshot is pending", async () => {
    searchParams = new URLSearchParams({ title: "T", content: "C" });
    const snapshot = Promise.withResolvers<undefined>();
    mocks.snapshot.mockReturnValue(snapshot.promise);
    mocks.mutateAsync.mockResolvedValue({ data: { id: "post-1" } });
    const { navigate } = renderPage();
    submit();
    submit();

    expect(mocks.snapshot).toHaveBeenCalledTimes(1);
    expect(mocks.mutateAsync).not.toHaveBeenCalled();
    await act(async () => snapshot.resolve(undefined));

    expect(mocks.mutateAsync).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledTimes(1);
  });

  it("ignores repeated submissions after creation while navigation is pending", async () => {
    searchParams = new URLSearchParams({ title: "T", content: "C" });
    mocks.mutateAsync.mockResolvedValue({ data: { id: "post-1" } });
    const { navigate } = renderPage();
    await act(async () => submit());
    expect(navigate).toHaveBeenCalledWith(expect.objectContaining({ href: "/forum/post-1" }));

    await act(async () => submit());

    expect(mocks.snapshot).toHaveBeenCalledTimes(1);
    expect(mocks.mutateAsync).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledTimes(1);
  });

  it("allows retrying after correcting a validation error", async () => {
    searchParams = new URLSearchParams({ content: "C" });
    mocks.mutateAsync.mockResolvedValue({ data: { id: "post-1" } });
    const { navigate } = renderPage();
    await act(async () => submit());
    expect(screen.getByText("Title is required")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Thread title"), { target: { value: "T" } });

    await act(async () => submit());

    expect(mocks.mutateAsync).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith(expect.objectContaining({ href: "/forum/post-1" }));
  });

  it("allows retrying after a failed create request", async () => {
    searchParams = new URLSearchParams({ title: "T", content: "C" });
    mocks.mutateAsync
      .mockRejectedValueOnce(new Error("Request failed"))
      .mockResolvedValueOnce({ data: { id: "post-1" } });
    const { navigate } = renderPage();
    await act(async () => submit());
    expect(screen.getByRole("alert")).toBeTruthy();

    await act(async () => submit());

    expect(mocks.mutateAsync).toHaveBeenCalledTimes(2);
    expect(navigate).toHaveBeenCalledWith(expect.objectContaining({ href: "/forum/post-1" }));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("clears the category error once a valid category is chosen", async () => {
    searchParams = new URLSearchParams({ title: "T", content: "C", category: "Bad" });
    renderPage();
    submit();

    expect(await screen.findByText(/Category must be lowercase/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Category"), { target: { value: "qubit" } });
    await waitFor(() => expect(screen.queryByText(/Category must be lowercase/)).toBeNull());
  });

  it("rejects content longer than 8000 characters", async () => {
    renderPage();
    fireEvent.change(screen.getByLabelText("Thread title"), {
      target: { value: "Title" },
    });
    fireEvent.change(await screen.findByLabelText("Content editor"), {
      target: { value: "a".repeat(8001) },
    });
    submit();

    expect(await screen.findByText("Content must be 8000 characters or fewer")).toBeTruthy();
    expect(mocks.mutateAsync).not.toHaveBeenCalled();
  });

  it("submits a normalized payload and redirects", async () => {
    searchParams = new URLSearchParams({ from: "status=open" });
    mocks.mutateAsync.mockResolvedValue({ data: { id: "post-1" } });
    const { navigate } = renderPage();
    fireEvent.change(screen.getByLabelText("Thread title"), {
      target: { value: "  Hello  " },
    });
    fireEvent.change(await screen.findByLabelText("Content editor"), {
      target: { value: "  body  " },
    });
    submit();

    await waitFor(() =>
      expect(mocks.mutateAsync).toHaveBeenCalledWith({
        data: {
          category: "qubit",
          title: "Hello",
          content: "body",
          content_blocks: [{ id: "b1" }],
          parent_id: null,
          labels: [],
          assignee_username: null,
          chip_id: null,
          target_type: null,
          target_id: null,
          cooldown_id: null,
          task_id: null,
        },
      }),
    );
    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith(
        expect.objectContaining({ href: "/forum/post-1?from=status%3Dopen" }),
      ),
    );
    expect(mocks.triggerAiReply).not.toHaveBeenCalled();
  });

  it("prefers the editor snapshot and triggers the AI reply on @qdash", async () => {
    mocks.snapshot.mockResolvedValue({
      markdown: "hi @qdash",
      blocks: [{ id: "s1" }],
    });
    mocks.mutateAsync.mockResolvedValue({ data: { id: "post-2" } });
    renderPage();
    fireEvent.change(screen.getByLabelText("Thread title"), {
      target: { value: "Title" },
    });
    submit();

    await waitFor(() =>
      expect(mocks.mutateAsync).toHaveBeenCalledWith({
        data: expect.objectContaining({
          content: "hi @qdash",
          content_blocks: [{ id: "s1" }],
        }),
      }),
    );
    await waitFor(() =>
      expect(mocks.triggerAiReply).toHaveBeenCalledWith(
        "post-2",
        "hi @qdash",
        expect.any(Function),
      ),
    );
  });

  it("keeps a thread that asks an unavailable Agent, with the reason, until the mention goes", async () => {
    setFeatureUnavailable("agent_runtime", "Docker Compose only.");
    searchParams = new URLSearchParams({ title: "T", content: "@qdash why?" });
    mocks.mutateAsync.mockResolvedValue({ data: { id: "post-1" } });
    const { navigate } = renderPage();
    const editor = await screen.findByLabelText("Content editor");
    await act(async () => submit());

    expect(screen.getByRole("alert")).toHaveTextContent(
      "@qdash cannot reply: Docker Compose only. Remove @qdash to post the thread.",
    );
    expect(mocks.mutateAsync).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();

    fireEvent.change(editor, { target: { value: "why?" } });
    await act(async () => submit());
    expect(mocks.mutateAsync).toHaveBeenCalledTimes(1);
    expect(mocks.triggerAiReply).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith(expect.objectContaining({ href: "/forum/post-1" }));
  });

  it("prefills the form from search params and sends the target", async () => {
    searchParams = new URLSearchParams({
      title: "Prefilled",
      content: "Some body",
      category: "coupling",
      labels: "a,b",
      chip_id: "64Qv3",
      target_type: "coupling",
      target_id: "0-1",
      task_id: "task-1",
    });
    mocks.mutateAsync.mockResolvedValue({ data: { id: "post-3" } });
    renderPage();

    expect((screen.getByLabelText("Thread title") as HTMLInputElement).value).toBe("Prefilled");
    expect((screen.getByLabelText("Target ID") as HTMLInputElement).value).toBe("0-1");
    submit();

    await waitFor(() =>
      expect(mocks.mutateAsync).toHaveBeenCalledWith({
        data: expect.objectContaining({
          category: "coupling",
          title: "Prefilled",
          content: "Some body",
          labels: ["a", "b"],
          chip_id: "64Qv3",
          target_type: "coupling",
          target_id: "0-1",
          task_id: "task-1",
        }),
      }),
    );
  });

  it("omits the target when the target id is empty", async () => {
    searchParams = new URLSearchParams({
      title: "T",
      content: "C",
      chip_id: "64Qv3",
    });
    mocks.mutateAsync.mockResolvedValue({ data: { id: "post-4" } });
    renderPage();
    submit();

    await waitFor(() =>
      expect(mocks.mutateAsync).toHaveBeenCalledWith({
        data: expect.objectContaining({
          chip_id: null,
          target_type: null,
          target_id: null,
        }),
      }),
    );
  });

  it("shows the server error as an alert separate from field errors", async () => {
    searchParams = new URLSearchParams({ title: "T", content: "C" });
    mocks.mutateAsync.mockRejectedValue({
      response: { data: { detail: "Thread rejected" } },
    });
    const { navigate } = renderPage();
    submit();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Thread rejected");
    expect(screen.getByLabelText("Thread title").getAttribute("aria-invalid")).toBe("false");
    expect(navigate).not.toHaveBeenCalled();
  });
});
