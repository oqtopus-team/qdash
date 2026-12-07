import { useMemo } from "react";

import { useListForumPosts } from "@/client/forum/forum";
import { useGetChipNotesSummary } from "@/client/note/note";
import type {
  GetChipNotesSummaryParams,
  TargetNoteEntry as SummaryTargetNoteEntry,
} from "@/schemas";
import { stripAiGeneratedNoteSections } from "@/components/features/metrics/TaskResultMemo";
import { useForumLabels } from "@/hooks/useForumLabels";
import type { MetricConfig } from "@/hooks/useMetricsConfig";

import type { ForumLinkEntry } from "./MetricNoteTooltip";
import type { NoteEntry, NoteEntryWithMetric } from "./MetricNotePanel";
import type { TargetNoteEntry as OverviewTargetNoteEntry } from "./OverviewTargetNoteModal";
import { mergeForumMarkerLabel, type MetricMap } from "./overviewMetricData";

const MIGRATED_METRIC_NOTES_TO_LATEST_CD_MARKER =
  "<!-- qdash:migrated-metric-notes-to-latest-cooldown -->";

interface UseOverviewAnnotationsArgs {
  selectedChip: string;
  forumCooldownId: string | null;
  noteScopeParams: GetChipNotesSummaryParams;
  qubitMetrics: MetricConfig[];
  couplingMetrics: MetricConfig[];
  couplingMetricData: Record<string, MetricMap | null>;
}

/** Collects the notes and linked forum posts the overview grids mark on each qubit and coupling. */
export function useOverviewAnnotations({
  selectedChip,
  forumCooldownId,
  noteScopeParams,
  qubitMetrics,
  couplingMetrics,
  couplingMetricData,
}: UseOverviewAnnotationsArgs) {
  // All notes for this chip (qubit/coupling general + per-metric + task) in one fetch.
  const { data: summaryData } = useGetChipNotesSummary(selectedChip, noteScopeParams, {
    query: { enabled: !!selectedChip, staleTime: 30_000 },
  });
  const summary = summaryData?.data;
  const { data: forumPostsResponse } = useListForumPosts(
    {
      chip_id: selectedChip || undefined,
      cooldown_id: forumCooldownId || undefined,
      status: null,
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

  const notesByMetric = useMemo(() => {
    const map: Record<string, Record<string, NoteEntry>> = {};
    const collect = (entries: SummaryTargetNoteEntry[] | undefined) => {
      (entries ?? []).forEach((entry) => {
        if (entry.note?.content?.includes(MIGRATED_METRIC_NOTES_TO_LATEST_CD_MARKER)) return;
        Object.entries(entry.metric_notes ?? {}).forEach(([metricKey, note]) => {
          const content = stripAiGeneratedNoteSections(note?.content ?? "");
          if (!content) return;
          if (!map[metricKey]) map[metricKey] = {};
          map[metricKey][entry.target_id] = {
            targetId: entry.target_id,
            metricKey,
            content,
            username: note?.updated_by ?? "",
            updatedAt: note?.updated_at ?? "",
          };
        });
      });
    };
    collect(summary?.qubits);
    collect(summary?.couplings);
    return map;
  }, [summary]);

  const notesByTarget = useMemo(() => {
    const titleByKey = new Map<string, string>();
    qubitMetrics.forEach((m) => titleByKey.set(m.key, m.title));
    couplingMetrics.forEach((m) => titleByKey.set(m.key, m.title));

    const map: Record<string, NoteEntryWithMetric[]> = {};
    const collect = (entries: SummaryTargetNoteEntry[] | undefined) => {
      (entries ?? []).forEach((entry) => {
        if (entry.note?.content?.includes(MIGRATED_METRIC_NOTES_TO_LATEST_CD_MARKER)) return;
        Object.entries(entry.metric_notes ?? {}).forEach(([metricKey, note]) => {
          const content = stripAiGeneratedNoteSections(note?.content ?? "");
          if (!content) return;
          if (!map[entry.target_id]) map[entry.target_id] = [];
          map[entry.target_id].push({
            targetId: entry.target_id,
            metricKey,
            metricTitle: titleByKey.get(metricKey) ?? metricKey,
            content,
            username: note?.updated_by ?? "",
            updatedAt: note?.updated_at ?? "",
          });
        });
      });
    };
    collect(summary?.qubits);
    collect(summary?.couplings);
    return map;
  }, [summary, qubitMetrics, couplingMetrics]);

  const targetNotesByTarget = useMemo(() => {
    const map: Record<string, OverviewTargetNoteEntry> = {};
    const collect = (entries: SummaryTargetNoteEntry[] | undefined) => {
      (entries ?? []).forEach((entry) => {
        const content = stripAiGeneratedNoteSections(entry.note?.content ?? "");
        const comments = entry.comments ?? [];
        if (!content && comments.length === 0) return;
        map[entry.target_id] = {
          targetId: entry.target_id,
          content,
          username: entry.note?.updated_by ?? "",
          updatedAt: entry.note?.updated_at ?? "",
          comments,
        };
      });
    };
    collect(summary?.qubits);
    collect(summary?.couplings);
    return map;
  }, [summary]);

  const targetNotedQids = useMemo(
    () => new Set(Object.keys(targetNotesByTarget).filter((targetId) => !targetId.includes("-"))),
    [targetNotesByTarget],
  );

  const targetNotedCouplings = useMemo(
    () => new Set(Object.keys(targetNotesByTarget).filter((targetId) => targetId.includes("-"))),
    [targetNotesByTarget],
  );

  const noteCouplingTopologyData = useMemo<MetricMap | null>(() => {
    const couplingIds = new Set<string>();
    Object.values(couplingMetricData).forEach((metricMap) => {
      Object.keys(metricMap ?? {}).forEach((targetId) => couplingIds.add(targetId));
    });
    Object.keys(notesByTarget).forEach((targetId) => {
      if (targetId.includes("-")) couplingIds.add(targetId);
    });
    Object.keys(targetNotesByTarget).forEach((targetId) => {
      if (targetId.includes("-")) couplingIds.add(targetId);
    });
    if (couplingIds.size === 0) return null;
    return Object.fromEntries(
      [...couplingIds].map((targetId) => [targetId, { value: null }]),
    ) as MetricMap;
  }, [couplingMetricData, notesByTarget, targetNotesByTarget]);

  return {
    forumLabels,
    forumLinkedQids,
    forumLinkedCouplings,
    forumLinksByTarget,
    notesByMetric,
    notesByTarget,
    targetNotesByTarget,
    targetNotedQids,
    targetNotedCouplings,
    noteCouplingTopologyData,
  };
}

/** Annotation maps shared by every topology grid on the overview page. */
export type OverviewAnnotations = ReturnType<typeof useOverviewAnnotations>;
