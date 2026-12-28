import { useEffect, useRef, useState } from "react";
import { AppLink } from "@/components/ui/AppLink";
import { useNavigate } from "@tanstack/react-router";
import { useSearchParams } from "@/hooks/url-state/useSearchParams";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, MessageSquare } from "lucide-react";

import {
  getGetForumPostQueryKey,
  getGetForumPostRepliesQueryKey,
  getListForumPostsQueryKey,
  useCreateForumPost,
  useDeleteForumPost,
  useUpdateForumPost,
} from "@/client/forum/forum";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { QdashBotAvatar } from "@/components/ui/UserAvatar";
import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";
import { useForumAiReply } from "@/hooks/useForumAiReply";
import { useForumLabels } from "@/hooks/useForumLabels";
import { useImageUpload } from "@/hooks/useImageUpload";
import type { ForumPostResponse } from "@/schemas";

import { isForumTerminalStatus } from "./categories";
import { type ForumBlockSnapshotGetter } from "./ForumBlockEditor";
import { postTargetContext } from "./forumTargets";
import { ForumDetailHeader } from "./forum-detail/ForumDetailHeader";
import { ForumDetailSidebar } from "./forum-detail/ForumDetailSidebar";
import { ForumPostBody } from "./forum-detail/ForumPostBody";
import { ForumBlockEditor } from "./forum-detail/LazyForumBlockEditor";
import { useForumDetailData } from "./forum-detail/useForumDetailData";

const REPLY_PAGE_SIZE = 100;

/** Page showing a forum thread with its replies and metadata controls. */
export function ForumDetailPage({ postId }: { postId: string }) {
  const navigate = useNavigate();
  const searchParams = useSearchParams();
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const { canEdit, isOwner } = useProject();
  const { uploadImage } = useImageUpload("forum");
  const currentUsername = user?.username;
  const [replyText, setReplyText] = useState("");
  const [replyBlocks, setReplyBlocks] = useState<Record<string, unknown>[]>([]);
  // Bumped after a successful reply to remount (reset) the composer editor.
  const [replyKey, setReplyKey] = useState(0);
  const [editingRoot, setEditingRoot] = useState(false);
  const [editingTitle, setEditingTitle] = useState(false);
  const [editTitle, setEditTitle] = useState("");
  const [editRootContent, setEditRootContent] = useState("");
  const [editRootBlocks, setEditRootBlocks] = useState<Record<string, unknown>[]>([]);
  const editRootSnapshotRef = useRef<ForumBlockSnapshotGetter | null>(null);
  const [targetDraftChipId, setTargetDraftChipId] = useState("");
  const [targetDraftType, setTargetDraftType] = useState<"qubit" | "coupling">("qubit");
  const [targetDraftId, setTargetDraftId] = useState("");
  const [cooldownDraftId, setCooldownDraftId] = useState("");
  const [editingReplyId, setEditingReplyId] = useState<string | null>(null);
  const [editReplyContent, setEditReplyContent] = useState("");
  const [editReplyBlocks, setEditReplyBlocks] = useState<Record<string, unknown>[]>([]);
  const [replyToDeleteId, setReplyToDeleteId] = useState<string | null>(null);
  const [isDeletingReply, setIsDeletingReply] = useState(false);
  const editReplySnapshotRef = useRef<ForumBlockSnapshotGetter | null>(null);
  const replyComposerSnapshotRef = useRef<ForumBlockSnapshotGetter | null>(null);
  const [replyLimit, setReplyLimit] = useState(REPLY_PAGE_SIZE);

  const {
    post,
    postLoading,
    replies,
    repliesLoading,
    categories,
    members,
    mentionCandidates,
    chips,
    cooldowns,
    linkedTargetContext,
    relatedTaskResults,
    relatedThreads,
  } = useForumDetailData({ postId, replyLimit, targetDraftChipId });

  const createMutation = useCreateForumPost();
  const updateMutation = useUpdateForumPost();
  const deleteMutation = useDeleteForumPost();
  const { labels } = useForumLabels();
  const {
    isGenerating,
    statusMessage: aiStatus,
    error: aiError,
    triggerAiReply,
  } = useForumAiReply();
  const fromQuery = searchParams.get("from");
  const forumReturnHref = fromQuery ? `/forum?${fromQuery.replace(/^\?/, "")}` : "/forum";

  useEffect(() => {
    if (!post) return;
    const context = postTargetContext(post);
    setTargetDraftChipId(context?.chipId ?? "");
    setTargetDraftType(context?.targetType ?? "qubit");
    setTargetDraftId(context?.targetId ?? "");
    setCooldownDraftId(post.cooldown_id ?? "");
  }, [post]);

  const invalidateThread = () => {
    queryClient.invalidateQueries({
      queryKey: getGetForumPostQueryKey(postId),
    });
    queryClient.invalidateQueries({
      queryKey: getGetForumPostRepliesQueryKey(postId),
    });
    queryClient.invalidateQueries({ queryKey: getListForumPostsQueryKey() });
  };

  const syncRootPostCache = (nextPost: ForumPostResponse) => {
    queryClient.setQueryData(getGetForumPostQueryKey(nextPost.id), (current: unknown) =>
      current && typeof current === "object" ? { ...current, data: nextPost } : current,
    );
  };

  const syncReplyCache = (nextReply: ForumPostResponse) => {
    queryClient.setQueriesData(
      { queryKey: getGetForumPostRepliesQueryKey(postId), exact: false },
      (current: unknown) => {
        if (!Array.isArray(current)) return current;
        return current.map((reply) =>
          reply && typeof reply === "object" && "id" in reply && reply.id === nextReply.id
            ? nextReply
            : reply,
        );
      },
    );
  };

  const handleStartEditRoot = () => {
    if (!post) return;
    setEditRootContent(post.content);
    setEditRootBlocks((post.content_blocks ?? []) as Record<string, unknown>[]);
    setEditingRoot(true);
  };

  const handleStartEditTitle = () => {
    if (!post) return;
    setEditTitle(post.title ?? "");
    setEditingTitle(true);
  };

  const handleSaveTitle = async () => {
    if (!post) return;
    const nextTitle = editTitle.trim() || null;
    const response = await updateMutation.mutateAsync({
      postId: post.id,
      data: {
        category: post.category,
        title: nextTitle,
        content: post.content,
        content_blocks: (post.content_blocks ?? []) as Record<string, unknown>[],
        labels: post.labels ?? [],
      },
    });
    syncRootPostCache(response.data);
    setEditingTitle(false);
    invalidateThread();
  };

  const handleSaveRoot = async () => {
    if (!post) return;
    const snapshot = await editRootSnapshotRef.current?.();
    const nextContent = (snapshot?.markdown ?? editRootContent).trim();
    const nextBlocks = snapshot?.blocks ?? editRootBlocks;
    if (!nextContent) return;
    const response = await updateMutation.mutateAsync({
      postId: post.id,
      data: {
        category: post.category,
        title: post.title ?? null,
        content: nextContent,
        content_blocks: nextBlocks,
        labels: post.labels ?? [],
      },
    });
    syncRootPostCache(response.data);
    setEditRootContent(nextContent);
    setEditRootBlocks(nextBlocks);
    setEditingRoot(false);
    invalidateThread();
  };

  const handleAddReply = async () => {
    if (!post) return;
    const snapshot = await replyComposerSnapshotRef.current?.();
    const trimmed = (snapshot?.markdown ?? replyText).trim();
    const nextBlocks = snapshot?.blocks ?? replyBlocks;
    if (!trimmed) return;
    await createMutation.mutateAsync({
      data: {
        category: post.category,
        title: null,
        content: trimmed,
        content_blocks: nextBlocks,
        parent_id: post.id,
      },
    });
    setReplyText("");
    setReplyBlocks([]);
    setReplyKey((key) => key + 1);
    invalidateThread();
    if (/@qdash\b/i.test(trimmed)) {
      triggerAiReply(post.id, trimmed, invalidateThread);
    }
  };

  const handleStartEditReply = (reply: ForumPostResponse) => {
    setEditingReplyId(reply.id);
    setEditReplyContent(reply.content);
    setEditReplyBlocks((reply.content_blocks ?? []) as Record<string, unknown>[]);
  };

  const handleSaveReply = async () => {
    if (!editingReplyId) return;
    const snapshot = await editReplySnapshotRef.current?.();
    const nextContent = (snapshot?.markdown ?? editReplyContent).trim();
    const nextBlocks = snapshot?.blocks ?? editReplyBlocks;
    if (!nextContent) return;
    const response = await updateMutation.mutateAsync({
      postId: editingReplyId,
      data: {
        title: null,
        content: nextContent,
        content_blocks: nextBlocks,
      },
    });
    syncReplyCache(response.data);
    setEditReplyContent(nextContent);
    setEditReplyBlocks(nextBlocks);
    setEditingReplyId(null);
    invalidateThread();
  };

  const updateRootMetadata = async ({
    category: nextCategory,
    labels: nextLabels,
    chipId: nextChipId,
    targetType: nextTargetType,
    targetId: nextTargetId,
    cooldownId: nextCooldownId,
    assigneeUsername: nextAssigneeUsername,
    status: nextStatus,
  }: {
    category?: string;
    labels?: string[];
    chipId?: string | null;
    targetType?: "qubit" | "coupling" | null;
    targetId?: string | null;
    cooldownId?: string | null;
    assigneeUsername?: string | null;
    status?: ForumPostResponse["status"];
  }) => {
    if (!post || !canManageMetadata) return;
    const response = await updateMutation.mutateAsync({
      postId: post.id,
      data: {
        category: nextCategory ?? post.category,
        content: post.content,
        content_blocks: (post.content_blocks ?? []) as Record<string, unknown>[],
        labels: nextLabels ?? post.labels ?? [],
        ...(nextStatus !== undefined ? { status: nextStatus } : {}),
        ...(nextCooldownId !== undefined ? { cooldown_id: nextCooldownId } : {}),
        ...(nextAssigneeUsername !== undefined ? { assignee_username: nextAssigneeUsername } : {}),
        ...(nextChipId !== undefined || nextTargetType !== undefined || nextTargetId !== undefined
          ? {
              chip_id: nextChipId,
              target_type: nextTargetType,
              target_id: nextTargetId,
            }
          : {}),
      },
    });
    syncRootPostCache(response.data);
    invalidateThread();
  };

  /** Toggles a label on the thread. */
  const togglePostLabel = (label: string) => {
    if (!post) return;
    const currentLabels = post.labels ?? [];
    const nextLabels = currentLabels.includes(label)
      ? currentLabels.filter((item) => item !== label)
      : [...currentLabels, label];
    updateRootMetadata({ labels: nextLabels });
  };

  const saveTargetMetadata = (
    nextChipId = targetDraftChipId,
    nextTargetType = targetDraftType,
    nextTargetId = targetDraftId,
  ) => {
    const chipId = nextChipId.trim();
    const targetId = nextTargetId.trim();
    if (!chipId || !targetId) return;
    updateRootMetadata({
      chipId,
      targetType: nextTargetType,
      targetId,
    });
  };

  const clearTargetMetadata = () => {
    setTargetDraftChipId("");
    setTargetDraftType("qubit");
    setTargetDraftId("");
    updateRootMetadata({ chipId: "", targetType: null, targetId: "" });
  };

  const saveCooldownMetadata = (nextCooldownId: string) => {
    setCooldownDraftId(nextCooldownId);
    updateRootMetadata({ cooldownId: nextCooldownId });
  };

  const saveAssigneeMetadata = (nextAssigneeUsername: string) => {
    updateRootMetadata({ assigneeUsername: nextAssigneeUsername || null });
  };

  const handleConfirmDeleteReply = async () => {
    if (!replyToDeleteId) return;
    setIsDeletingReply(true);
    try {
      await deleteMutation.mutateAsync({ postId: replyToDeleteId });
      invalidateThread();
      setReplyToDeleteId(null);
    } finally {
      setIsDeletingReply(false);
    }
  };

  if (postLoading) {
    return (
      <div className="flex justify-center py-16">
        <span className="loading loading-spinner loading-lg" />
      </div>
    );
  }

  if (!post) {
    return (
      <div className="flex flex-col items-center justify-center gap-4 py-16">
        <p className="text-base-content/60">Forum thread not found</p>
        <AppLink href={forumReturnHref} className="btn btn-sm btn-ghost">
          <ArrowLeft data-icon="inline-start" />
          Back to Forum
        </AppLink>
      </div>
    );
  }

  const targetContext = linkedTargetContext;
  // QDash refuses to change the text of an agent feedback thread, which speaks as QDash.
  const canManageContent = !post.agent_feedback && (isOwner || currentUsername === post.username);
  const canManageMetadata = canEdit || currentUsername === post.username;
  const isTerminal = isForumTerminalStatus(post.status);

  return (
    <div className="mx-auto max-w-6xl">
      <ForumDetailHeader
        post={post}
        replies={replies}
        repliesLoading={repliesLoading}
        canEditTitle={canManageMetadata && !post.agent_feedback}
        isUpdating={updateMutation.isPending}
        editingTitle={editingTitle}
        editTitle={editTitle}
        onEditTitleChange={setEditTitle}
        onStartEditTitle={handleStartEditTitle}
        onSaveTitle={handleSaveTitle}
        onCancelEditTitle={() => setEditingTitle(false)}
        onBack={() => navigate({ href: forumReturnHref })}
      />

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_280px]">
        <div className="min-w-0">
          <ForumPostBody
            post={post}
            currentUsername={currentUsername}
            canEdit={canManageContent}
            onEdit={handleStartEditRoot}
            editing={editingRoot}
            editContent={editRootContent}
            editInitialBlocks={editRootBlocks}
            editLegacyMarkdown={post.content}
            onEditChange={(blocks, markdown) => {
              setEditRootBlocks(blocks);
              setEditRootContent(markdown);
            }}
            onCancel={() => setEditingRoot(false)}
            onSave={handleSaveRoot}
            saving={updateMutation.isPending}
            onImageUpload={uploadImage}
            editorSnapshotRef={editRootSnapshotRef}
            mentionCandidates={mentionCandidates}
          />

          <div className="divider text-xs text-base-content/40">
            <MessageSquare className="h-3.5 w-3.5" />
            Discussion
          </div>

          <div className="mb-4 ml-4 space-y-2 border-l-2 border-base-300 pl-4">
            {repliesLoading ? (
              <div className="flex justify-center py-3">
                <span className="loading loading-spinner loading-sm" />
              </div>
            ) : replies.length > 0 ? (
              <>
                {replies.map((reply) => (
                  <ForumPostBody
                    key={reply.id}
                    post={reply}
                    currentUsername={currentUsername}
                    currentUserId={user?.user_id}
                    isOwner={isOwner}
                    onEdit={() => handleStartEditReply(reply)}
                    onDelete={() => setReplyToDeleteId(reply.id)}
                    editing={editingReplyId === reply.id}
                    editContent={editReplyContent}
                    editInitialBlocks={editReplyBlocks}
                    editLegacyMarkdown={reply.content}
                    onEditChange={(blocks, markdown) => {
                      setEditReplyBlocks(blocks);
                      setEditReplyContent(markdown);
                    }}
                    onCancel={() => setEditingReplyId(null)}
                    onSave={handleSaveReply}
                    saving={updateMutation.isPending}
                    onImageUpload={uploadImage}
                    editorSnapshotRef={editReplySnapshotRef}
                    mentionCandidates={mentionCandidates}
                  />
                ))}
                {replies.length >= replyLimit && (
                  <div className="flex justify-center py-2">
                    <button
                      className="btn btn-ghost btn-sm"
                      onClick={() => setReplyLimit((current) => current + REPLY_PAGE_SIZE)}
                    >
                      Load more
                    </button>
                  </div>
                )}
              </>
            ) : (
              <p className="py-2 text-xs text-base-content/40">No replies yet</p>
            )}
            {isGenerating && (
              <div className="rounded-lg border border-primary/30 bg-primary/5 p-4 text-sm">
                <div className="flex items-center gap-2">
                  <QdashBotAvatar size={24} />
                  <span className="badge badge-sm badge-primary">qdash</span>
                  <span className="loading loading-dots loading-xs" />
                  <span className="text-xs text-base-content/60">{aiStatus}</span>
                </div>
              </div>
            )}
            {aiError && <div className="px-2 py-1 text-xs text-error">{aiError}</div>}
          </div>

          <div className="ml-4 pb-8 pl-4">
            {isTerminal ? (
              <div className="rounded-lg border border-base-300 bg-base-200/60 p-3 text-sm text-base-content/60">
                This thread is resolved.
              </div>
            ) : (
              <div>
                <ForumBlockEditor
                  key={replyKey}
                  onChange={(blocks, markdown) => {
                    setReplyBlocks(blocks);
                    setReplyText(markdown);
                  }}
                  onImageUpload={uploadImage}
                  snapshotRef={replyComposerSnapshotRef}
                  mentionCandidates={mentionCandidates}
                />
                <div className="mt-2 flex items-center justify-between gap-2">
                  <span className="text-xs text-base-content/50">
                    Type <kbd className="kbd kbd-xs">/</kbd> for blocks. Use{" "}
                    <span className="font-mono">@username</span> to mention members.
                  </span>
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    onClick={handleAddReply}
                    disabled={!replyText.trim() || createMutation.isPending}
                  >
                    {createMutation.isPending ? (
                      <span className="loading loading-spinner loading-xs" />
                    ) : (
                      "Reply"
                    )}
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>

        <ForumDetailSidebar
          post={post}
          categories={categories}
          chips={chips}
          cooldowns={cooldowns}
          members={members}
          labels={labels}
          targetContext={targetContext}
          relatedTaskResults={relatedTaskResults}
          relatedThreads={relatedThreads}
          canManageMetadata={canManageMetadata}
          isUpdating={updateMutation.isPending}
          targetDraftChipId={targetDraftChipId}
          targetDraftType={targetDraftType}
          targetDraftId={targetDraftId}
          cooldownDraftId={cooldownDraftId}
          setTargetDraftChipId={setTargetDraftChipId}
          setTargetDraftType={setTargetDraftType}
          setTargetDraftId={setTargetDraftId}
          onUpdateMetadata={updateRootMetadata}
          saveTargetMetadata={saveTargetMetadata}
          clearTargetMetadata={clearTargetMetadata}
          saveCooldownMetadata={saveCooldownMetadata}
          saveAssigneeMetadata={saveAssigneeMetadata}
          togglePostLabel={togglePostLabel}
        />
      </div>

      <ConfirmDialog
        open={replyToDeleteId !== null}
        title="Delete reply?"
        description="This reply will be permanently deleted. This action cannot be undone."
        confirmLabel="Delete reply"
        onConfirm={handleConfirmDeleteReply}
        onOpenChange={(open) => !open && setReplyToDeleteId(null)}
        pending={isDeletingReply}
        destructive
      />
    </div>
  );
}
