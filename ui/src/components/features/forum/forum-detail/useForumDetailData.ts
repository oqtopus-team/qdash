"use client";

import { useMemo } from "react";

import { useListChips } from "@/client/chip/chip";
import { useListCooldowns } from "@/client/cooldown/cooldown";
import { useListProjectMembers } from "@/client/projects/projects";
import { useListTaskResults } from "@/client/task-result/task-result";
import {
  useGetForumPost,
  useGetForumPostReplies,
  useListForumCategories,
  useListForumPosts,
} from "@/client/forum/forum";
import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";

import { toForumCategoryDefinition } from "../categories";
import { type ForumMentionCandidate } from "../ForumBlockEditor";
import { postTargetContext } from "../forumTargets";

/** Loads a forum thread, its replies, and the lookup data used by its metadata sidebar. */
export function useForumDetailData({
  postId,
  replyLimit,
  targetDraftChipId,
}: {
  postId: string;
  replyLimit: number;
  targetDraftChipId: string;
}) {
  const { user } = useAuth();
  const { projectId } = useProject();
  const currentUsername = user?.username;

  const { data: postResponse, isLoading: postLoading } = useGetForumPost(postId, {
    query: { staleTime: 30_000 },
  });
  const post = postResponse?.data ?? null;
  const { data: repliesResponse, isLoading: repliesLoading } = useGetForumPostReplies(
    postId,
    { skip: 0, limit: replyLimit },
    { query: { enabled: !!post } },
  );
  const { data: membersResponse } = useListProjectMembers(projectId ?? "", {
    query: { enabled: !!projectId, staleTime: 60_000 },
  });
  const replies = repliesResponse?.data ?? [];
  const { data: categoriesResponse } = useListForumCategories(undefined, {
    query: { staleTime: 60_000 },
  });
  const categories = useMemo(
    () => categoriesResponse?.data.categories.map(toForumCategoryDefinition) ?? [],
    [categoriesResponse?.data.categories],
  );
  const members = useMemo(
    () => (membersResponse?.data.members ?? []).filter((member) => member.status === "active"),
    [membersResponse?.data.members],
  );
  const mentionCandidates: ForumMentionCandidate[] = useMemo(
    () => [
      { id: "qdash", label: "QDash" },
      { id: "project", label: "Project", secondaryLabel: "Notify all project members" },
      ...members
        .filter((member) => member.username !== currentUsername)
        .map((member) => ({
          id: member.username,
          label: member.display_name || member.username,
          secondaryLabel: member.organization ?? undefined,
        })),
    ],
    [currentUsername, members],
  );
  const { data: chipsResponse } = useListChips({ query: { staleTime: 60_000 } });
  const chips = useMemo(
    () =>
      [...(chipsResponse?.data.chips ?? [])].sort((a, b) => {
        const aTime = a.installed_at ? new Date(a.installed_at).getTime() : 0;
        const bTime = b.installed_at ? new Date(b.installed_at).getTime() : 0;
        return bTime - aTime || b.chip_id.localeCompare(a.chip_id);
      }),
    [chipsResponse?.data.chips],
  );
  const { data: cooldownsResponse } = useListCooldowns(
    { chip_id: targetDraftChipId || undefined },
    { query: { enabled: !!targetDraftChipId || !!post?.cooldown_id, staleTime: 60_000 } },
  );
  const cooldowns = useMemo(
    () =>
      [...(cooldownsResponse?.data.cooldowns ?? [])].sort((a, b) => {
        const aTime = a.started_at ? new Date(a.started_at).getTime() : 0;
        const bTime = b.started_at ? new Date(b.started_at).getTime() : 0;
        return bTime - aTime || b.cooldown_id.localeCompare(a.cooldown_id);
      }),
    [cooldownsResponse?.data.cooldowns],
  );
  const linkedTargetContext = post ? postTargetContext(post) : null;
  const { data: relatedTaskResultsResponse } = useListTaskResults(
    {
      chip_id: linkedTargetContext?.chipId,
      qid: linkedTargetContext?.targetId,
      skip: 0,
      limit: 5,
    },
    { query: { enabled: !!linkedTargetContext, staleTime: 30_000 } },
  );
  const { data: relatedThreadsResponse } = useListForumPosts(
    {
      chip_id: linkedTargetContext?.chipId,
      target_type: linkedTargetContext?.targetType,
      target_id: linkedTargetContext?.targetId,
      status: null,
      skip: 0,
      limit: 6,
    },
    { query: { enabled: !!linkedTargetContext, staleTime: 30_000 } },
  );
  const relatedTaskResults = relatedTaskResultsResponse?.data.items ?? [];
  const relatedThreads = useMemo(
    () =>
      (relatedThreadsResponse?.data.posts ?? []).filter((item) => item.id !== postId).slice(0, 5),
    [postId, relatedThreadsResponse?.data.posts],
  );

  return {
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
  };
}
