import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import type { ForumPostResponse } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

import { ForumPostBody } from "../forum-detail/ForumPostBody";

vi.mock("../forum-detail/LazyForumBlockEditor", () => ({ ForumBlockEditor: () => null }));
vi.mock("../ForumPostContent", () => ({
  ForumPostContent: ({ content }: { content: string }) => <p>{content}</p>,
}));

afterEach(() => cleanup());

function renderReply(
  fields: Partial<ForumPostResponse>,
  viewer: { currentUserId: string; isOwner?: boolean },
) {
  const time = "2026-01-01T00:00:00Z";
  const onDelete = vi.fn();
  const post: ForumPostResponse = {
    id: "reply-1",
    project_id: "p1",
    parent_id: "post-1",
    category: "system",
    username: "qdash",
    user_id: "reporter",
    content: "Another report",
    created_at: time,
    updated_at: time,
    ...fields,
  };
  render(
    <ForumPostBody
      post={post}
      currentUsername="alice"
      {...viewer}
      onEdit={() => {}}
      onDelete={onDelete}
      editing={false}
      editContent=""
      editInitialBlocks={[]}
      editLegacyMarkdown=""
      onEditChange={() => {}}
      onCancel={() => {}}
      onSave={() => {}}
      saving={false}
      onImageUpload={async () => ""}
    />,
  );
  return onDelete;
}

const button = (name: string) => screen.queryByRole("button", { name });

describe("ForumPostBody", () => {
  it.each([
    ["its reporter", { currentUserId: "reporter" }],
    ["a project owner", { currentUserId: "someone", isOwner: true }],
  ])("lets %s withdraw an agent report's reply, but not edit it", async (_name, viewer) => {
    const onDelete = renderReply({}, viewer);

    expect(button("Edit")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(onDelete).toHaveBeenCalledOnce();
    await expectNoA11yViolations();
  });

  it.each([
    ["an agent report's reply to another member", {}, { currentUserId: "someone" }],
    [
      "an assistant's reply to an owner",
      { is_ai_reply: true, user_id: null },
      { currentUserId: "someone", isOwner: true },
    ],
  ])("offers no action on %s", (_name, fields, viewer) => {
    renderReply(fields, viewer);
    expect(button("Edit")).toBeNull();
    expect(button("Delete")).toBeNull();
  });

  it("keeps both actions on the user's own reply", () => {
    renderReply({ username: "alice", user_id: "alice-id" }, { currentUserId: "alice-id" });
    expect(button("Edit")).not.toBeNull();
    expect(button("Delete")).not.toBeNull();
  });
});
