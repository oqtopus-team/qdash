import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

import { OverviewTargetForumDialog } from "../OverviewTargetForumDialog";

const mocks = vi.hoisted(() => ({
  posts: vi.fn<() => unknown[]>(),
  total: vi.fn<() => number | undefined>(),
  listParams: vi.fn(),
}));

vi.mock("@/client/forum/forum", () => ({
  useListForumPosts: (params: unknown) => {
    mocks.listParams(params);
    return { data: { data: { posts: mocks.posts(), total: mocks.total() } } };
  },
}));
vi.mock("@/hooks/useForumLabels", () => ({ useForumLabels: () => ({ labels: [] }) }));

const post = (index: number) => ({
  id: `post-${index}`,
  number: index,
  title: `Topic ${index}`,
  chip_id: "64Q",
  target_type: "coupling",
  target_id: "0-1",
  labels: [],
  reply_count: 2,
});

describe("OverviewTargetForumDialog", () => {
  beforeEach(() => mocks.posts.mockReturnValue([]));
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  function renderDialog(onClose = vi.fn()) {
    renderWithRouter(
      <OverviewTargetForumDialog chipId="64Q" targetId="0-1" cooldownId="cd-1" onClose={onClose} />,
    );
    return onClose;
  }

  it("links to the target's forum topics and to a prefilled new topic", async () => {
    mocks.posts.mockReturnValue([post(1), { ...post(2), target_id: "1-2" }]);
    renderDialog();

    const topic = await screen.findByRole("link", { name: /Topic 1/ });
    expect(topic.getAttribute("href")).toBe("/forum/post-1");
    // A post about another target is not listed even when the API returns it.
    expect(screen.queryByRole("link", { name: /Topic 2/ })).toBeNull();
    expect(mocks.listParams).toHaveBeenLastCalledWith(
      expect.objectContaining({
        chip_id: "64Q",
        target_id: "0-1",
        cooldown_id: "cd-1",
        status: "all",
      }),
    );

    const draft = new URL(
      screen.getByRole("link", { name: "New topic" }).getAttribute("href") ?? "",
      "http://qdash.test",
    );
    expect(draft.pathname).toBe("/forum/new");
    expect(draft.searchParams.get("target_id")).toBe("0-1");
    expect(draft.searchParams.get("cooldown_id")).toBe("cd-1");
    await expectNoA11yViolations();
  });

  it("links the topics it leaves out, counted by the API, to the filtered forum", async () => {
    mocks.posts.mockReturnValue(Array.from({ length: 50 }, (_, index) => post(index + 1)));
    mocks.total.mockReturnValue(63);
    renderDialog();

    const more = await screen.findByRole("link", { name: "+55 more discussions" });
    const url = new URL(more.getAttribute("href") ?? "", "http://qdash.test");
    expect(url.pathname).toBe("/forum");
    expect(Object.fromEntries(url.searchParams)).toEqual({
      forum_status: "all",
      forum_chip: "64Q",
      forum_target: "0-1",
      forum_cooldown: "cd-1",
    });
  });

  it("shows an empty state and closes", async () => {
    const onClose = renderDialog();

    expect(await screen.findByText("No linked forum discussions yet.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
