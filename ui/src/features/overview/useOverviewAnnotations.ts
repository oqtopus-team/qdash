import { useMemo } from "react";

import { useListForumPosts } from "@/client/forum/forum";
import { useForumLabels } from "@/hooks/useForumLabels";

import type { ForumLinkEntry } from "./MetricTooltip";
import { mergeForumMarkerLabel, type MetricMap } from "./overviewMetricData";

interface UseOverviewAnnotationsArgs {
  selectedChip: string;
  forumCooldownId: string | null;
  couplingMetricData: Record<string, MetricMap | null>;
}

/** Collects the linked forum posts the overview grids mark on each qubit and coupling. */
export function useOverviewAnnotations({
  selectedChip,
  forumCooldownId,
  couplingMetricData,
}: UseOverviewAnnotationsArgs) {
  const { data: forumPostsResponse } = useListForumPosts(
    {
      chip_id: selectedChip || undefined,
      cooldown_id: forumCooldownId || undefined,
      status: "all",
      limit: 200,
    },
    { query: { enabled: !!selectedChip, staleTime: 30_000 } },
  );
  const { labels: forumLabels } = useForumLabels();

  const forumLinkedQids = useMemo(() => {
    const targets: Record<string, string | null> = {};
    (forumPostsResponse?.data.posts ?? []).forEach((post) => {
      if (post.target_type === "qubit" && post.target_id) {
        targets[post.target_id] = mergeForumMarkerLabel(targets[post.target_id], post.labels);
      }
    });
    return targets;
  }, [forumPostsResponse?.data.posts]);

  const forumLinkedCouplings = useMemo(() => {
    const targets: Record<string, string | null> = {};
    (forumPostsResponse?.data.posts ?? []).forEach((post) => {
      if (post.target_type === "coupling" && post.target_id) {
        targets[post.target_id] = mergeForumMarkerLabel(targets[post.target_id], post.labels);
      }
    });
    return targets;
  }, [forumPostsResponse?.data.posts]);

  const forumLinksByTarget = useMemo(() => {
    const targets: Record<string, ForumLinkEntry[]> = {};
    (forumPostsResponse?.data.posts ?? []).forEach((post) => {
      if (!post.target_id || (post.target_type !== "qubit" && post.target_type !== "coupling")) {
        return;
      }
      const entries = targets[post.target_id] ?? [];
      entries.push({
        id: post.id,
        number: post.number,
        title: post.title,
        labels: post.labels ?? [],
        status: post.status,
        replyCount: post.reply_count ?? 0,
      });
      targets[post.target_id] = entries;
    });
    return targets;
  }, [forumPostsResponse?.data.posts]);

  // Lets the forum topic grid draw couplings when the topology itself lists none.
  const couplingTopologyData = useMemo<MetricMap | null>(() => {
    const couplingIds = new Set(Object.keys(forumLinkedCouplings));
    Object.values(couplingMetricData).forEach((metricMap) => {
      Object.keys(metricMap ?? {}).forEach((targetId) => couplingIds.add(targetId));
    });
    if (couplingIds.size === 0) return null;
    return Object.fromEntries([...couplingIds].map((targetId) => [targetId, { value: null }]));
  }, [couplingMetricData, forumLinkedCouplings]);

  return {
    forumLabels,
    forumLinkedQids,
    forumLinkedCouplings,
    forumLinksByTarget,
    couplingTopologyData,
  };
}

/** Annotation maps shared by every topology grid on the overview page. */
export type OverviewAnnotations = ReturnType<typeof useOverviewAnnotations>;
