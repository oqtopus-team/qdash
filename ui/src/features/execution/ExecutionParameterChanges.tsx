import { useMemo, useState } from "react";

import { ChevronRight } from "lucide-react";

import { useListExecutions } from "@/client/execution/execution";
import { useCompareExecutions } from "@/client/provenance/provenance";
import { ParameterLineageDialog } from "@/features/provenance/ParameterLineageDialog";
import { QubitTile } from "@/components/ui/QubitTile";
import { formatParameterValue } from "@/lib/formatParameterValue";
import type { ProvenanceTarget } from "@/lib/provenanceTarget";
import type { ParameterDiffResponse } from "@/schemas";

/** How many of the chip's latest runs to search for the one just before this execution. */
const EXECUTION_WINDOW = 50;
/** Targets listed when a parameter is expanded, before the list folds behind "Show all". */
const VISIBLE_TARGETS = 10;

/**
 * "removed" is the API's word for a parameter the previous run wrote and this run did not; the
 * published value is untouched, so the UI calls it "not written by this run".
 */
type DiffKind = "changed" | "added" | "removed";

interface TargetChange {
  row: ParameterDiffResponse;
  kind: DiffKind;
  /** Absolute relative change, used for ordering; new and unwritten values sort first. */
  magnitude: number;
}

interface ValueSummary {
  median: number;
  min: number;
  max: number;
  count: number;
}

/** Every change to one parameter across the chip, so a 100-qubit run reads as ~20 rows. */
interface ParameterGroup {
  parameterName: string;
  targets: TargetChange[];
  changed: number;
  added: number;
  removed: number;
  /** The target with the largest relative change, if any value changed. */
  largest: TargetChange | null;
  /** Median absolute relative change over the targets that have one. */
  medianPercent: number | null;
  /** Summary of numeric values written by this run (or before-values when none were written). */
  valueSummary: ValueSummary | null;
}

function compareTargetId(a: string, b: string): number {
  return a.localeCompare(b, undefined, { numeric: true });
}

function summarizeValues(values: number[]): ValueSummary | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  const med = sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
  return {
    median: med,
    min: sorted[0],
    max: sorted[sorted.length - 1],
    count: sorted.length,
  };
}

function formatValueSummary(summary: ValueSummary): string {
  const med = formatParameterValue(summary.median);
  if (summary.count === 1 || summary.min === summary.max) return med;
  return `median ${med} (${formatParameterValue(summary.min)}–${formatParameterValue(summary.max)})`;
}

function changeText(change: TargetChange): string {
  if (change.kind === "added") return "new";
  if (change.kind === "removed") return "not written";
  const percent = change.row.delta_percent;
  if (percent === null || percent === undefined) return "-";
  return `${percent > 0 ? "+" : ""}${percent.toFixed(2)} %`;
}

function median(values: number[]): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function groupByParameter(diff: {
  changed_parameters: ParameterDiffResponse[];
  added_parameters: ParameterDiffResponse[];
  removed_parameters: ParameterDiffResponse[];
}): ParameterGroup[] {
  const groups = new Map<string, ParameterGroup>();
  const add = (row: ParameterDiffResponse, kind: DiffKind) => {
    const group = groups.get(row.parameter_name) ?? {
      parameterName: row.parameter_name,
      targets: [],
      changed: 0,
      added: 0,
      removed: 0,
      largest: null,
      medianPercent: null,
      valueSummary: null,
    };
    const magnitude =
      kind === "changed" ? Math.abs(row.delta_percent ?? 0) : Number.POSITIVE_INFINITY;
    group.targets.push({ row, kind, magnitude });
    group[kind] += 1;
    groups.set(row.parameter_name, group);
  };
  diff.changed_parameters.forEach((row) => add(row, "changed"));
  diff.added_parameters.forEach((row) => add(row, "added"));
  diff.removed_parameters.forEach((row) => add(row, "removed"));

  for (const group of groups.values()) {
    group.targets.sort(
      (a, b) => b.magnitude - a.magnitude || compareTargetId(a.row.qid, b.row.qid),
    );
    const changedTargets = group.targets.filter((target) => target.kind === "changed");
    group.largest = changedTargets[0] ?? null;
    group.medianPercent = median(
      changedTargets
        .map((target) => target.row.delta_percent)
        .filter((percent): percent is number => typeof percent === "number")
        .map(Math.abs),
    );
    const writtenValues = group.targets
      .filter((target) => target.kind !== "removed")
      .map((target) => target.row.value_after)
      .filter((value): value is number => typeof value === "number" && Number.isFinite(value));
    const fallbackValues =
      writtenValues.length > 0
        ? writtenValues
        : group.targets
            .map((target) => target.row.value_before)
            .filter(
              (value): value is number => typeof value === "number" && Number.isFinite(value),
            );
    group.valueSummary = summarizeValues(fallbackValues);
  }
  return [...groups.values()].sort(
    (a, b) =>
      (b.largest?.magnitude ?? (b.added + b.removed > 0 ? Number.POSITIVE_INFINITY : -1)) -
        (a.largest?.magnitude ?? (a.added + a.removed > 0 ? Number.POSITIVE_INFINITY : -1)) ||
      a.parameterName.localeCompare(b.parameterName),
  );
}

function countText(group: ParameterGroup): string {
  const parts = [];
  if (group.changed) parts.push(`${group.changed} changed`);
  if (group.added) parts.push(`${group.added} new`);
  if (group.removed) parts.push(`${group.removed} not written by this run`);
  return parts.join(", ");
}

function ParameterGroupRow({
  group,
  onSelect,
}: {
  group: ParameterGroup;
  onSelect: (target: ProvenanceTarget, kind: DiffKind) => void;
}) {
  const [showAll, setShowAll] = useState(false);
  const visible = showAll ? group.targets : group.targets.slice(0, VISIBLE_TARGETS);
  return (
    <details className="group rounded-lg border border-base-300">
      <summary className="flex cursor-pointer list-none flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 hover:bg-base-200">
        <ChevronRight
          className="size-3.5 shrink-0 text-base-content/50 transition-transform group-open:rotate-90"
          aria-hidden="true"
        />
        <span className="min-w-40 font-medium">{group.parameterName}</span>
        <span className="text-xs text-base-content/60">{countText(group)}</span>
        {(group.valueSummary || group.largest) && (
          <span className="ml-auto flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
            {group.valueSummary && (
              <span className="font-mono text-base-content/80 tabular-nums">
                {formatValueSummary(group.valueSummary)}
              </span>
            )}
            {group.largest && (
              <span className="flex items-center gap-1.5">
                <span className="text-base-content/50">largest</span>
                <QubitTile qid={group.largest.row.qid} />
                <span className="font-mono tabular-nums">{changeText(group.largest)}</span>
                {group.medianPercent !== null && group.changed > 1 && (
                  <span className="text-base-content/50">
                    , median {group.medianPercent.toFixed(2)} %
                  </span>
                )}
              </span>
            )}
          </span>
        )}
      </summary>
      <div className="overflow-x-auto border-t border-base-300">
        <table className="table table-xs">
          <thead>
            <tr>
              <th>Target</th>
              <th className="text-right">Before</th>
              <th className="text-right">After</th>
              <th className="text-right">Change</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {visible.map((change) => (
              <tr key={`${change.kind}:${change.row.qid}`}>
                <td>
                  <QubitTile qid={change.row.qid} />
                </td>
                <td className="text-right font-mono">
                  {formatParameterValue(change.row.value_before)}
                </td>
                <td className="text-right font-mono">
                  {formatParameterValue(change.row.value_after)}
                </td>
                <td className="text-right font-mono text-base-content/70">{changeText(change)}</td>
                <td className="text-right">
                  <button
                    type="button"
                    className="btn btn-ghost btn-xs"
                    onClick={() =>
                      onSelect(
                        { parameterName: group.parameterName, qid: change.row.qid },
                        change.kind,
                      )
                    }
                    aria-label={`Lineage of ${group.parameterName} ${change.row.qid}`}
                  >
                    Lineage
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {group.targets.length > visible.length && (
          <button
            type="button"
            className="btn btn-ghost btn-xs w-full rounded-t-none"
            onClick={() => setShowAll(true)}
          >
            Show all {group.targets.length} targets
          </button>
        )}
      </div>
    </details>
  );
}

/**
 * Values this execution wrote to the calibration database, compared with the chip's run just
 * before it. Changes are grouped by parameter, ordered by the largest relative change, so a
 * chip-wide run stays readable; expanding a parameter lists its targets, each with the lineage of
 * the version shown.
 */
export function ExecutionParameterChanges({
  chipId,
  executionId,
}: {
  chipId: string;
  executionId: string;
}) {
  // The chip's own runs, newest first, so the predecessor is never another chip's run.
  const {
    data: executionsResponse,
    isLoading: isListLoading,
    isError: isListError,
  } = useListExecutions(
    { chip_id: chipId, limit: EXECUTION_WINDOW },
    { query: { enabled: !!chipId } },
  );
  const executions = useMemo(
    () => executionsResponse?.data?.executions ?? [],
    [executionsResponse],
  );
  const index = executions.findIndex((execution) => execution.execution_id === executionId);
  const previousId = index >= 0 ? executions[index + 1]?.execution_id : undefined;
  const { data, isLoading, isError } = useCompareExecutions(
    { execution_id_before: previousId ?? "", execution_id_after: executionId },
    { query: { enabled: !!previousId } },
  );
  const [target, setTarget] = useState<ProvenanceTarget | null>(null);
  const [filter, setFilter] = useState("");
  const diff = data?.data;
  const groups = useMemo(() => (diff ? groupByParameter(diff) : []), [diff]);
  const distinctTargetCount = useMemo(() => {
    const qids = new Set<string>();
    for (const group of groups) {
      for (const entry of group.targets) qids.add(entry.row.qid);
    }
    return qids.size;
  }, [groups]);
  const filteredGroups = useMemo(() => {
    const normalized = filter.trim().toLowerCase();
    if (!normalized) return groups;
    const targetNeedle = normalized.replace(/^q/, "");
    return groups.flatMap((group) => {
      if (group.parameterName.toLowerCase().includes(normalized)) return [group];
      const matched = group.targets.filter((entry) =>
        entry.row.qid.toLowerCase().includes(targetNeedle),
      );
      if (matched.length === 0) return [];
      return [{ ...group, targets: matched }];
    });
  }, [groups, filter]);

  if (isListLoading || (previousId && isLoading)) {
    return <div className="skeleton h-16 w-full" />;
  }
  if (isListError) {
    return (
      <p role="alert" className="text-sm text-base-content/60">
        Parameter changes could not be loaded.
      </p>
    );
  }
  if (index < 0) {
    return (
      <p className="text-sm text-base-content/60">
        This run is not among the chip&apos;s last {EXECUTION_WINDOW} runs, so there is nothing to
        compare it with.
      </p>
    );
  }
  if (!previousId) {
    return (
      <p className="text-sm text-base-content/60">
        This is the chip&apos;s earliest recorded run; there is no earlier run to compare against.
      </p>
    );
  }
  if (isError || !diff) {
    return (
      <p role="alert" className="text-sm text-base-content/60">
        Parameter changes could not be loaded.
      </p>
    );
  }

  const entryCount = groups.reduce((sum, group) => sum + group.targets.length, 0);
  return (
    <div className="space-y-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-base-content/60">
          Compared with <span className="font-mono text-base-content">{previousId}</span>:{" "}
          {groups.length} parameters differ across {distinctTargetCount} targets ({entryCount}{" "}
          entries), largest change first.{" "}
          {diff.removed_parameters.length > 0 &&
            "A value not written by this run keeps the previous run's version. "}
          Expand a parameter for its targets and their lineage.
        </p>
        {groups.length > 0 && (
          <input
            type="search"
            className="input input-xs w-56"
            aria-label="Filter parameters or targets"
            placeholder="Filter parameter or target..."
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          />
        )}
      </div>
      {groups.length === 0 ? (
        <p className="text-base-content/60">No published value differs from the previous run.</p>
      ) : filteredGroups.length === 0 ? (
        <p className="text-base-content/60">
          No parameter or target matches &ldquo;{filter}&rdquo;.
        </p>
      ) : (
        <div className="space-y-2">
          {filteredGroups.map((group) => (
            <ParameterGroupRow
              key={group.parameterName}
              group={group}
              onSelect={(selected, kind) =>
                // A value this run did not write is the previous run's version.
                setTarget({
                  ...selected,
                  executionId: kind === "removed" ? previousId : executionId,
                  chipId,
                })
              }
            />
          ))}
        </div>
      )}
      <ParameterLineageDialog target={target} onClose={() => setTarget(null)} />
    </div>
  );
}
