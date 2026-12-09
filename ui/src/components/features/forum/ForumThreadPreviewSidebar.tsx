"use client";

import { useEffect, useState } from "react";
import { AppLink } from "@/components/ui/AppLink";
import { ExternalLink, MessageSquare, Pencil, X } from "lucide-react";

import { useGetForumPost, useGetForumPostReplies } from "@/client/forum/forum";
import { UserAvatar } from "@/components/ui/UserAvatar";
import { formatRelativeTime } from "@/lib/utils/datetime";

import {
  formatForumPostNumber,
  getForumCategory,
  getForumLabel,
  getForumStatus,
  type ForumCategoryDefinition,
  type ForumLabelDefinition,
} from "./categories";
import { ForumLabelBadge } from "./ForumLabelBadge";
import { ForumPostContent } from "./ForumPostContent";
import { ForumThreadMetadataEditor } from "./ForumThreadMetadataEditor";
import { formatTargetLabel, postTargetContext } from "./forumTargets";
import { useForumThreadMetadata } from "./useForumThreadMetadata";

/** Sidebar previewing a selected forum thread with editable metadata. */
export function ForumThreadPreviewSidebar({
  postId,
  categories,
  labels,
  currentUsername,
  canEditMetadata,
  projectId,
  returnQuery,
  onClose,
}: {
  postId: string | null;
  categories: ForumCategoryDefinition[];
  labels: ForumLabelDefinition[];
  currentUsername?: string;
  canEditMetadata: boolean;
  projectId?: string | null;
  returnQuery: string;
  onClose: () => void;
}) {
  const [editingMetadata, setEditingMetadata] = useState(false);

  const {
    data: postResponse,
    isLoading,
    isError,
  } = useGetForumPost(postId ?? "", {
    query: { enabled: !!postId, staleTime: 30_000 },
  });
  const { data: repliesResponse, isLoading: repliesLoading } = useGetForumPostReplies(
    postId ?? "",
    { skip: 0, limit: 5 },
    { query: { enabled: !!postId, staleTime: 30_000 } },
  );

  const post = postResponse?.data;
  const replies = repliesResponse?.data ?? [];
  const isOpen = !!postId;
  const category = post ? getForumCategory(post.category, categories) : null;
  const postLabels = post?.labels ?? [];
  const statusDef = getForumStatus(post?.status);
  const StatusIcon = statusDef.icon;
  const targetContext = post ? postTargetContext(post) : null;
  const canManageMetadata = !!post && (canEditMetadata || currentUsername === post.username);

  useEffect(() => {
    setEditingMetadata(false);
  }, [postId]);

  const metadata = useForumThreadMetadata({
    post,
    editingMetadata,
    canManageMetadata,
    projectId,
  });

  return (
    <div
      className={`fixed right-0 top-0 z-50 h-full w-full overflow-y-auto border-l border-base-300 bg-base-100 p-4 shadow-xl transition-transform duration-200 sm:w-3/4 sm:p-6 lg:w-2/5 ${
        isOpen ? "translate-x-0" : "translate-x-full"
      }`}
    >
      <button
        type="button"
        onClick={onClose}
        className="btn btn-ghost btn-sm btn-circle absolute right-3 top-3 sm:right-4 sm:top-4"
        aria-label="Close forum thread preview"
      >
        <X className="h-4 w-4" />
      </button>

      {postId && (
        <div className="pr-8 pt-8">
          {isLoading ? (
            <div className="flex justify-center py-12">
              <span className="loading loading-spinner loading-lg" />
            </div>
          ) : isError || !post ? (
            <div className="alert alert-error">
              <span>Failed to load forum thread.</span>
            </div>
          ) : (
            <div className="space-y-5">
              <header>
                <div className="mb-2 flex flex-wrap items-center gap-2">
                  {category && (
                    <span className={`badge badge-sm ${category.badgeClass}`}>
                      {category.shortLabel}
                    </span>
                  )}
                  {postLabels.map((labelKey) => (
                    <ForumLabelBadge key={labelKey} label={getForumLabel(labelKey, labels)} />
                  ))}
                  <span className={`badge badge-sm gap-1 ${statusDef.badgeClass}`}>
                    <StatusIcon className="h-3 w-3" />
                    {statusDef.label}
                  </span>
                </div>
                <h2 className="text-sm font-medium leading-tight">
                  {formatForumPostNumber(post.number) && (
                    <span className="mr-2 font-mono text-sm text-base-content/50">
                      {formatForumPostNumber(post.number)}
                    </span>
                  )}
                  {post.title || "Untitled thread"}
                </h2>
                <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-base-content/50">
                  <span>Opened by {post.username}</span>
                  <span>{formatRelativeTime(post.created_at)}</span>
                  <span className="inline-flex items-center gap-1">
                    <MessageSquare className="h-3.5 w-3.5" />
                    {post.reply_count ?? 0} replies
                  </span>
                </div>
                <div className="mt-3 flex flex-wrap gap-2">
                  <AppLink
                    href={
                      returnQuery
                        ? `/forum/${post.id}?from=${encodeURIComponent(returnQuery)}`
                        : `/forum/${post.id}`
                    }
                    className="btn btn-primary btn-sm"
                  >
                    <ExternalLink data-icon="inline-start" />
                    Open full page
                  </AppLink>
                  {canManageMetadata && (
                    <button
                      type="button"
                      className={`btn btn-sm ${editingMetadata ? "btn-neutral" : "btn-outline"}`}
                      onClick={() => setEditingMetadata((open) => !open)}
                    >
                      <Pencil data-icon="inline-start" />
                      Edit metadata
                    </button>
                  )}
                </div>
              </header>

              {(targetContext || post.cooldown_id || post.assignee_username) && (
                <div className="rounded-lg bg-base-200/60 p-3 text-xs">
                  <div className="grid gap-2 sm:grid-cols-2">
                    {targetContext && (
                      <div>
                        <div className="text-base-content/45">Target</div>
                        <div className="mt-1 font-medium">
                          {formatTargetLabel(targetContext.targetType, targetContext.targetId)} -{" "}
                          {targetContext.chipId}
                        </div>
                      </div>
                    )}
                    {post.cooldown_id && (
                      <div>
                        <div className="text-base-content/45">Cooldown</div>
                        <div className="mt-1 font-medium">{post.cooldown_id}</div>
                      </div>
                    )}
                    {post.assignee_username && (
                      <div>
                        <div className="text-base-content/45">Assignee</div>
                        <div className="mt-1 font-medium">{post.assignee_username}</div>
                      </div>
                    )}
                  </div>
                </div>
              )}

              {editingMetadata && canManageMetadata && (
                <ForumThreadMetadataEditor
                  post={post}
                  categories={categories}
                  labels={labels}
                  hasTarget={!!targetContext}
                  metadata={metadata}
                />
              )}

              <section>
                <h3 className="mb-2 text-xs font-medium text-base-content/60">Root thread</h3>
                <div className="rounded-lg border border-base-300 bg-base-100 p-4">
                  <ForumPostContent
                    content={post.content}
                    contentBlocks={post.content_blocks}
                    markdownClassName="text-sm text-base-content/80"
                  />
                </div>
              </section>

              <section>
                <h3 className="mb-2 text-xs font-medium text-base-content/60">Recent replies</h3>
                {repliesLoading ? (
                  <div className="flex justify-center py-4">
                    <span className="loading loading-spinner loading-sm" />
                  </div>
                ) : replies.length > 0 ? (
                  <div className="space-y-2">
                    {replies.map((reply) => (
                      <div key={reply.id} className="rounded-lg border border-base-300 p-3">
                        <div className="mb-2 flex items-center gap-2 text-xs text-base-content/50">
                          <UserAvatar username={reply.username} size={20} />
                          <span>{reply.username}</span>
                          <span>{formatRelativeTime(reply.created_at)}</span>
                        </div>
                        <ForumPostContent
                          content={reply.content}
                          contentBlocks={reply.content_blocks}
                          markdownPreview
                          markdownClassName="line-clamp-3 text-sm text-base-content/70"
                        />
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="rounded-lg border border-base-300 bg-base-200/40 p-3 text-sm text-base-content/55">
                    No replies yet
                  </div>
                )}
              </section>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
