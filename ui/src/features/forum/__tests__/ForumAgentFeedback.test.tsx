import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import type { ForumPostResponse, ListForumPostsParams } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

import { ForumDetailHeader } from "../forum-detail/ForumDetailHeader";
import { ForumPageContent } from "../ForumPageContent";
import { ForumThreadCard } from "../ForumThreadCard";

const mocks = vi.hoisted(() => ({
  listParams: [] as ListForumPostsParams[],
  posts: [] as ForumPostResponse[],
  mutation: () => ({ mutate: () => {}, mutateAsync: async () => {}, isPending: false }),
}));

vi.mock("@tanstack/react-query", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tanstack/react-query")>()),
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}));
vi.mock("@/client/forum/forum", () => ({
  getGetForumPostQueryKey: () => ["forum-post"],
  getListForumCategoriesQueryKey: () => ["forum-categories"],
  getListForumPostsQueryKey: () => ["forum-posts"],
  useCreateForumCategory: mocks.mutation,
  useDeleteForumCategory: mocks.mutation,
  useUpdateForumPost: mocks.mutation,
  useGetForumPost: () => ({ data: undefined, isLoading: false }),
  useGetForumPostReplies: () => ({ data: undefined, isLoading: false }),
  useListForumCategories: () => ({ data: undefined }),
  useListForumPosts: (params: ListForumPostsParams) => {
    mocks.listParams.push(params);
    return {
      data: { data: { posts: mocks.posts, total: mocks.posts.length } },
      isLoading: false,
      isError: false,
      refetch: vi.fn(),
    };
  },
}));
vi.mock("@/client/chip/chip", () => ({ useListChips: () => ({ data: undefined }) }));
vi.mock("@/client/cooldown/cooldown", () => ({ useListCooldowns: () => ({ data: undefined }) }));
vi.mock("@/client/projects/projects", () => ({
  useListProjectMembers: () => ({ data: undefined }),
}));
vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({ user: { username: "alice" } }),
}));
vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ canEdit: true, isOwner: false, projectId: "p1" }),
}));
// happy-dom rejects the animations the list cancels when it unmounts.
vi.mock("@/hooks/useAutoAnimate", () => ({ useAutoAnimate: () => () => {} }));
vi.mock("@/hooks/useForumLabels", () => ({ useForumLabels: () => ({ labels: [] }) }));

function feedbackPost(occurrences: number | null): ForumPostResponse {
  const time = "2026-01-01T00:00:00Z";
  return {
    id: "post-1",
    project_id: "p1",
    number: 7,
    category: "system",
    username: "qdash",
    title: "[MCP Feedback][bug] List the chips",
    content: "Report",
    created_at: time,
    updated_at: time,
    agent_feedback:
      occurrences === null
        ? null
        : {
            category: "bug",
            fingerprint: "0123456789abcdef",
            occurrence_count: occurrences,
            first_reported_at: time,
            last_reported_at: time,
          },
  };
}

const lastParams = () => mocks.listParams[mocks.listParams.length - 1];
const toggle = () => screen.getByRole("button", { name: "Agent feedback" });

beforeEach(() => {
  mocks.listParams = [];
  mocks.posts = [];
});
afterEach(() => cleanup());

describe("agent feedback filter", () => {
  it("toggles the source filter and its URL parameter", () => {
    const { navigate } = renderWithRouter(<ForumPageContent />, { url: "/forum?forum_page=2" });
    expect(toggle()).toHaveAttribute("aria-pressed", "false");
    expect(lastParams()?.source).toBeUndefined();

    fireEvent.click(toggle());

    expect(toggle()).toHaveAttribute("aria-pressed", "true");
    expect(lastParams()).toMatchObject({ source: "agent_feedback", skip: 0 });
    expect(navigate).toHaveBeenLastCalledWith(
      expect.objectContaining({ href: "/forum?forum_source=agent_feedback", replace: true }),
    );

    fireEvent.click(toggle());

    expect(lastParams()?.source).toBeUndefined();
    expect(navigate).toHaveBeenLastCalledWith(expect.objectContaining({ href: "/forum" }));
  });

  it("starts from the URL, keeps the other filters, and is cleared with them", () => {
    const { navigate } = renderWithRouter(<ForumPageContent />, {
      url: "/forum?forum_source=agent_feedback",
    });
    expect(toggle()).toHaveAttribute("aria-pressed", "true");

    fireEvent.click(screen.getByRole("tab", { name: "Resolved" }));
    expect(lastParams()).toMatchObject({ source: "agent_feedback", status: "resolved" });
    expect(navigate).toHaveBeenLastCalledWith(
      expect.objectContaining({
        href: "/forum?forum_status=resolved&forum_source=agent_feedback",
      }),
    );

    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(toggle()).toHaveAttribute("aria-pressed", "false");
    expect(lastParams()).toMatchObject({ source: undefined, status: "resolved" });
  });

  it("ignores an unknown source in the URL", () => {
    renderWithRouter(<ForumPageContent />, { url: "/forum?forum_source=human" });
    expect(toggle()).toHaveAttribute("aria-pressed", "false");
    expect(lastParams()?.source).toBeUndefined();
  });

  it("has no accessibility violations", async () => {
    mocks.posts = [feedbackPost(3)];
    renderWithRouter(<ForumPageContent />, { url: "/forum?forum_source=agent_feedback" });
    expect(screen.getByText("×3")).toBeInTheDocument();
    await expectNoA11yViolations();
  });
});

describe("occurrence badge", () => {
  const card = (post: ForumPostResponse) => (
    <ForumThreadCard
      post={post}
      categories={[]}
      labels={[]}
      isSelected={false}
      onSelect={() => {}}
    />
  );
  const header = (post: ForumPostResponse) => (
    <ForumDetailHeader
      post={post}
      replies={[]}
      repliesLoading={false}
      canEditTitle={false}
      isUpdating={false}
      editingTitle={false}
      editTitle=""
      onEditTitleChange={() => {}}
      onStartEditTitle={() => {}}
      onSaveTitle={() => {}}
      onCancelEditTitle={() => {}}
      onBack={() => {}}
    />
  );

  it.each([
    ["thread card", card],
    ["detail header", header],
  ])("shows a repeated report on the %s only", async (_name, view) => {
    const { rerender } = render(view(feedbackPost(3)));
    expect(screen.getByText("×3")).toBeInTheDocument();
    expect(screen.getByText("Reported 3 times")).toBeInTheDocument();
    await expectNoA11yViolations();

    for (const count of [1, null]) {
      rerender(view(feedbackPost(count)));
      expect(screen.queryByText(/×/)).toBeNull();
    }
  });
});
