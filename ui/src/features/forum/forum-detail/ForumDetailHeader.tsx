import { ArrowLeft, Pencil } from "lucide-react";

import { CopyLinkButton } from "@/components/ui/CopyLinkButton";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/Tooltip";
import { formatRelativeTime } from "@/lib/utils/datetime";
import type { ForumPostResponse } from "@/schemas";

import { formatForumPostNumber, getForumStatus } from "../categories";
import { ForumOccurrenceBadge } from "../ForumOccurrenceBadge";
import { ForumThreadDownloadButton } from "../ForumThreadDownloadButton";

/** Thread title row with back navigation, inline title editing, and export. */
export function ForumDetailHeader({
  post,
  replies,
  repliesLoading,
  canEditTitle,
  isUpdating,
  editingTitle,
  editTitle,
  onEditTitleChange,
  onStartEditTitle,
  onSaveTitle,
  onCancelEditTitle,
  onBack,
}: {
  post: ForumPostResponse;
  replies: ForumPostResponse[];
  repliesLoading: boolean;
  canEditTitle: boolean;
  isUpdating: boolean;
  editingTitle: boolean;
  editTitle: string;
  onEditTitleChange: (title: string) => void;
  onStartEditTitle: () => void;
  onSaveTitle: () => void;
  onCancelEditTitle: () => void;
  onBack: () => void;
}) {
  const statusDef = getForumStatus(post.status);
  const StatusIcon = statusDef.icon;

  return (
    <div className="mb-6 flex min-w-0 items-start gap-3">
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            className="btn btn-square btn-ghost btn-sm shrink-0"
            onClick={onBack}
            aria-label="Back to forum"
          >
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          </button>
        </TooltipTrigger>
        <TooltipContent>Back to forum</TooltipContent>
      </Tooltip>
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-start gap-2">
          {formatForumPostNumber(post.number) && (
            <span className="badge badge-outline mt-1 shrink-0">
              {formatForumPostNumber(post.number)}
            </span>
          )}
          {editingTitle ? (
            <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
              <input
                className="input input-bordered input-sm min-w-0 flex-1"
                value={editTitle}
                onChange={(event) => onEditTitleChange(event.target.value)}
                placeholder="Thread title"
              />
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={onSaveTitle}
                disabled={isUpdating}
              >
                Save
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={onCancelEditTitle}>
                Cancel
              </button>
            </div>
          ) : (
            <h1 className="min-w-0 flex-1 truncate text-xl font-medium">
              {post.title || "Untitled thread"}
            </h1>
          )}
          {canEditTitle && !editingTitle && (
            <Tooltip>
              <TooltipTrigger asChild>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm btn-square shrink-0 text-base-content/40 hover:text-primary"
                  onClick={onStartEditTitle}
                  aria-label="Edit title"
                >
                  <Pencil className="h-4 w-4" aria-hidden="true" />
                </button>
              </TooltipTrigger>
              <TooltipContent>Edit title</TooltipContent>
            </Tooltip>
          )}
          {!editingTitle && (
            <>
              <CopyLinkButton className="btn btn-ghost btn-sm shrink-0" />
              <ForumThreadDownloadButton post={post} replies={replies} disabled={repliesLoading} />
            </>
          )}
        </div>
        <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-base-content/50">
          <span>Opened by {post.username}</span>
          <span>{formatRelativeTime(post.created_at)}</span>
          <span className={`badge badge-sm gap-1 ${statusDef.badgeClass}`}>
            <StatusIcon className="h-3 w-3" />
            {statusDef.label}
          </span>
          <ForumOccurrenceBadge post={post} />
        </div>
      </div>
    </div>
  );
}
