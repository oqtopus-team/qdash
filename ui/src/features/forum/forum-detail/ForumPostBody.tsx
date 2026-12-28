import type { MutableRefObject, ReactNode } from "react";
import { Pencil, Trash2 } from "lucide-react";

import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/Tooltip";
import { QdashBotAvatar, UserAvatar } from "@/components/ui/UserAvatar";
import { formatRelativeTime } from "@/lib/utils/datetime";
import type { ForumPostResponse } from "@/schemas";

import { type ForumBlockSnapshotGetter, type ForumMentionCandidate } from "../ForumBlockEditor";
import { ForumPostContent } from "../ForumPostContent";
import { ForumBlockEditor } from "./LazyForumBlockEditor";

function isEdited(createdAt: string, updatedAt: string): boolean {
  return Math.abs(new Date(updatedAt).getTime() - new Date(createdAt).getTime()) > 1000;
}

/** Whether `post` is a reply QDash wrote for an agent's report; its `user_id` is the reporter. */
function isFeedbackReply(post: ForumPostResponse): boolean {
  return (
    post.username === "qdash" && !post.is_ai_reply && Boolean(post.parent_id) && !!post.user_id
  );
}

/** A single thread post or reply, switching to an inline block editor while editing. */
export function ForumPostBody({
  post,
  currentUsername,
  currentUserId,
  isOwner = false,
  canEdit: canEditOverride,
  onEdit,
  onDelete,
  editing,
  editContent,
  editInitialBlocks,
  editLegacyMarkdown,
  editMetaControls,
  onEditChange,
  onCancel,
  onSave,
  saving,
  onImageUpload,
  editorSnapshotRef,
  mentionCandidates,
}: {
  post: ForumPostResponse;
  currentUsername?: string;
  currentUserId?: string;
  /** Whether the user owns the project, and may withdraw any agent report from it. */
  isOwner?: boolean;
  canEdit?: boolean;
  onEdit: () => void;
  onDelete?: () => void;
  editing: boolean;
  /** Current markdown projection — used only to gate the Save button. */
  editContent: string;
  editInitialBlocks: Record<string, unknown>[];
  editLegacyMarkdown: string;
  editMetaControls?: ReactNode;
  onEditChange: (blocks: Record<string, unknown>[], markdown: string) => void;
  onCancel: () => void;
  onSave: () => void;
  saving: boolean;
  onImageUpload: (file: File) => Promise<string>;
  editorSnapshotRef?: MutableRefObject<ForumBlockSnapshotGetter | null>;
  mentionCandidates?: ForumMentionCandidate[];
}) {
  const canEdit = canEditOverride ?? currentUsername === post.username;
  const isAi = post.is_ai_reply || post.username === "qdash";
  const showsEdit = canEdit && !isAi;
  const showsDelete =
    !!onDelete &&
    (showsEdit || (isFeedbackReply(post) && (isOwner || post.user_id === currentUserId)));

  return (
    <div
      className={`rounded-lg border p-4 ${
        isAi ? "border-primary/30 bg-primary/5" : "border-base-300 bg-base-100"
      }`}
    >
      <div className="mb-2 flex items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {isAi ? <QdashBotAvatar size={24} /> : <UserAvatar username={post.username} size={24} />}
          <span className={`badge badge-sm ${isAi ? "badge-primary" : "badge-neutral"}`}>
            {post.username}
          </span>
          <span className="text-xs text-base-content/40">
            {formatRelativeTime(post.created_at)}
          </span>
          {isEdited(post.created_at, post.updated_at) && (
            <span className="text-xs italic text-base-content/30">(edited)</span>
          )}
        </div>
        {(showsEdit || showsDelete) && !editing && (
          <div className="flex items-center gap-1">
            {showsEdit && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm btn-square text-base-content/40 hover:text-primary"
                    onClick={onEdit}
                    aria-label="Edit"
                  >
                    <Pencil className="h-4 w-4" aria-hidden="true" />
                  </button>
                </TooltipTrigger>
                <TooltipContent>Edit</TooltipContent>
              </Tooltip>
            )}
            {showsDelete && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm btn-square text-base-content/40 hover:text-error"
                    onClick={onDelete}
                    aria-label="Delete"
                  >
                    <Trash2 className="h-4 w-4" aria-hidden="true" />
                  </button>
                </TooltipTrigger>
                <TooltipContent>Delete</TooltipContent>
              </Tooltip>
            )}
          </div>
        )}
      </div>
      {editing ? (
        <div className="space-y-3">
          {editMetaControls}
          <ForumBlockEditor
            initialBlocks={editInitialBlocks}
            legacyMarkdown={editLegacyMarkdown}
            onChange={onEditChange}
            onImageUpload={onImageUpload}
            snapshotRef={editorSnapshotRef}
            mentionCandidates={mentionCandidates}
          />
          <div className="flex justify-end gap-2">
            <button className="btn btn-ghost btn-sm" onClick={onCancel}>
              Cancel
            </button>
            <button
              className="btn btn-primary btn-sm"
              onClick={onSave}
              disabled={!editContent.trim() || saving}
            >
              {saving ? <span className="loading loading-spinner loading-xs" /> : "Save"}
            </button>
          </div>
        </div>
      ) : (
        <ForumPostContent
          content={post.content}
          contentBlocks={post.content_blocks}
          markdownClassName="text-sm text-base-content/80"
          aboutTaskId={post.parent_id ? null : post.task_id}
        />
      )}
    </div>
  );
}
