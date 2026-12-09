"use client";

import { useEffect, useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { useListChips } from "@/client/chip/chip";
import { useListCooldowns } from "@/client/cooldown/cooldown";
import { useListProjectMembers } from "@/client/projects/projects";
import {
  getGetForumPostQueryKey,
  getListForumPostsQueryKey,
  useUpdateForumPost,
} from "@/client/forum/forum";
import type { ForumPostResponse } from "@/schemas";

import { postTargetContext } from "./forumTargets";

/** Draft state, lookup data, and save actions for editing a forum thread's metadata. */
export function useForumThreadMetadata({
  post,
  editingMetadata,
  canManageMetadata,
  projectId,
}: {
  post: ForumPostResponse | undefined;
  editingMetadata: boolean;
  canManageMetadata: boolean;
  projectId?: string | null;
}) {
  const queryClient = useQueryClient();
  const [targetDraftChipId, setTargetDraftChipId] = useState("");
  const [targetDraftType, setTargetDraftType] = useState<"qubit" | "coupling">("qubit");
  const [targetDraftId, setTargetDraftId] = useState("");
  const [cooldownDraftId, setCooldownDraftId] = useState("");

  const { data: membersResponse } = useListProjectMembers(projectId ?? "", {
    query: { enabled: !!projectId && editingMetadata, staleTime: 60_000 },
  });
  const { data: chipsResponse } = useListChips({
    query: { enabled: editingMetadata, staleTime: 60_000 },
  });
  const updateMutation = useUpdateForumPost();
  const members = useMemo(
    () => (membersResponse?.data.members ?? []).filter((member) => member.status === "active"),
    [membersResponse?.data.members],
  );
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
    {
      query: {
        enabled: editingMetadata && (!!targetDraftChipId || !!post?.cooldown_id),
        staleTime: 60_000,
      },
    },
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
  const selectedCooldown = cooldowns.find((cooldown) => cooldown.cooldown_id === cooldownDraftId);

  useEffect(() => {
    if (!post || editingMetadata) return;
    const context = postTargetContext(post);
    setTargetDraftChipId(context?.chipId ?? "");
    setTargetDraftType(context?.targetType ?? "qubit");
    setTargetDraftId(context?.targetId ?? "");
    setCooldownDraftId(post.cooldown_id ?? "");
  }, [editingMetadata, post]);

  const syncPostCache = (nextPost: ForumPostResponse) => {
    queryClient.setQueryData(getGetForumPostQueryKey(nextPost.id), (current: unknown) =>
      current && typeof current === "object" ? { ...current, data: nextPost } : current,
    );
    queryClient.invalidateQueries({ queryKey: getListForumPostsQueryKey() });
  };

  const updateMetadata = async ({
    category: nextCategory,
    labels: nextLabels,
    chipId: nextChipId,
    targetType: nextTargetType,
    targetId: nextTargetId,
    cooldownId: nextCooldownId,
    assigneeUsername: nextAssigneeUsername,
  }: {
    category?: string;
    labels?: string[];
    chipId?: string | null;
    targetType?: "qubit" | "coupling" | null;
    targetId?: string | null;
    cooldownId?: string | null;
    assigneeUsername?: string | null;
  }) => {
    if (!post || !canManageMetadata) return;
    const response = await updateMutation.mutateAsync({
      postId: post.id,
      data: {
        category: nextCategory ?? post.category,
        title: post.title ?? null,
        content: post.content,
        content_blocks: (post.content_blocks ?? []) as Record<string, unknown>[],
        labels: nextLabels ?? post.labels ?? [],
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
    syncPostCache(response.data);
  };

  /** Toggles a label on the thread. */
  const togglePostLabel = (labelId: string) => {
    if (!post) return;
    const currentLabels = post.labels ?? [];
    const nextLabels = currentLabels.includes(labelId)
      ? currentLabels.filter((item) => item !== labelId)
      : [...currentLabels, labelId];
    updateMetadata({ labels: nextLabels });
  };

  const saveTargetMetadata = (
    nextChipId = targetDraftChipId,
    nextTargetType = targetDraftType,
    nextTargetId = targetDraftId,
  ) => {
    const chipId = nextChipId.trim();
    const targetId = nextTargetId.trim();
    if (!chipId || !targetId) return;
    updateMetadata({ chipId, targetType: nextTargetType, targetId });
  };

  const clearTargetMetadata = () => {
    setTargetDraftChipId("");
    setTargetDraftType("qubit");
    setTargetDraftId("");
    setCooldownDraftId("");
    updateMetadata({ chipId: "", targetType: null, targetId: "", cooldownId: "" });
  };

  const saveCooldownMetadata = (nextCooldownId: string) => {
    setCooldownDraftId(nextCooldownId);
    updateMetadata({ cooldownId: nextCooldownId });
  };

  const saveAssigneeMetadata = (nextAssigneeUsername: string) => {
    updateMetadata({ assigneeUsername: nextAssigneeUsername || null });
  };

  return {
    updateMutation,
    members,
    chips,
    cooldowns,
    selectedCooldown,
    targetDraftChipId,
    setTargetDraftChipId,
    targetDraftType,
    setTargetDraftType,
    targetDraftId,
    setTargetDraftId,
    cooldownDraftId,
    setCooldownDraftId,
    updateMetadata,
    togglePostLabel,
    saveTargetMetadata,
    clearTargetMetadata,
    saveCooldownMetadata,
    saveAssigneeMetadata,
  };
}

export type ForumThreadMetadata = ReturnType<typeof useForumThreadMetadata>;
