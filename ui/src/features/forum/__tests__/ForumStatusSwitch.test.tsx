import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import type { ListForumPostsParams } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

import { ForumPageContent } from "../ForumPageContent";

const mocks = vi.hoisted(() => ({
  listParams: [] as ListForumPostsParams[],
  isLoading: false,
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
      data: mocks.isLoading ? undefined : { data: { posts: [], total: 7 } },
      isLoading: mocks.isLoading,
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
vi.mock("@/hooks/useForumLabels", () => ({ useForumLabels: () => ({ labels: [] }) }));

describe("ForumPageContent status switch", () => {
  beforeEach(() => {
    mocks.listParams = [];
    mocks.isLoading = false;
  });
  afterEach(() => cleanup());

  it("shows the total only on the selected status and filters by the clicked status", () => {
    const { navigate } = renderWithRouter(<ForumPageContent />, { url: "/forum" });

    const tablist = screen.getByRole("tablist", { name: "Forum status" });
    expect(tablist.classList.contains("tabs-boxed")).toBe(true);
    const selected = screen.getByRole("tab", { selected: true });
    expect(selected.textContent).toBe("Open7");
    expect(screen.getByRole("tab", { name: "Resolved" }).querySelector(".badge")).toBeNull();

    fireEvent.click(screen.getByRole("tab", { name: "Resolved" }));

    expect(screen.getByRole("tab", { selected: true }).textContent).toBe("Resolved7");
    expect(mocks.listParams[mocks.listParams.length - 1]?.status).toBe("resolved");
    expect(navigate).toHaveBeenLastCalledWith(
      expect.objectContaining({
        href: "/forum?forum_status=resolved",
        replace: true,
        resetScroll: false,
      }),
    );
  });

  it("selects All from the URL and asks for every status", () => {
    renderWithRouter(<ForumPageContent />, { url: "/forum?forum_status=all" });

    expect(screen.getByRole("tab", { selected: true }).textContent).toBe("All7");
    const params = mocks.listParams[mocks.listParams.length - 1];
    // A null would be left out of the request, and the API lists open threads by default.
    expect(AXIOS_INSTANCE.getUri({ url: "/forum/posts", params })).toContain("status=all");
  });

  it("filters by the target in the URL until it is cleared", async () => {
    const { navigate } = renderWithRouter(<ForumPageContent />, {
      url: "/forum?forum_status=all&forum_cooldown=cd-1&forum_chip=64Q&forum_target=0-1",
    });

    expect(mocks.listParams[mocks.listParams.length - 1]).toMatchObject({
      status: "all",
      cooldown_id: "cd-1",
      chip_id: "64Q",
      target_type: "coupling",
      target_id: "0-1",
    });
    await expectNoA11yViolations();

    fireEvent.click(screen.getByRole("button", { name: /Clear target filter/ }));

    expect(mocks.listParams[mocks.listParams.length - 1]?.target_id).toBeUndefined();
    expect(navigate).toHaveBeenLastCalledWith(
      expect.objectContaining({ href: "/forum?forum_cooldown=cd-1&forum_status=all" }),
    );
  });

  it("reads qubit 0 as a target", () => {
    renderWithRouter(<ForumPageContent />, { url: "/forum?forum_chip=64Q&forum_target=0" });

    expect(mocks.listParams[mocks.listParams.length - 1]).toMatchObject({
      target_type: "qubit",
      target_id: "0",
    });
  });

  it("hides the count badge while the list loads", () => {
    mocks.isLoading = true;
    renderWithRouter(<ForumPageContent />, { url: "/forum" });

    expect(screen.getByRole("tab", { selected: true }).textContent).toBe("Open");
  });
});
