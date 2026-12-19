import { useMemo, useState } from "react";

import { isAxiosError } from "axios";
import { AppLink } from "@/components/ui/AppLink";
import { ArrowLeft, ExternalLink, GitBranch } from "lucide-react";

import {
  useGetParameterHistory,
  useGetProvenanceEntity,
  useGetProvenanceImpact,
  useGetProvenanceLineage,
} from "@/client/provenance/provenance";
import { QubitTile } from "@/components/ui/QubitTile";
import { formatParameterValue } from "@/lib/formatParameterValue";
import type { ProvenanceTarget } from "@/lib/provenanceTarget";
import { formatDateTime } from "@/lib/utils/datetime";
import type { LineageEdgeResponse, LineageNodeResponse, ParameterVersionResponse } from "@/schemas";

import { LineageGraphDialog } from "./LineageGraphDialog";

/** Only the values a run read and the values derived from it; the full graph is a separate view. */
const DIRECT_HOPS = 1;
/** Versions offered in the version selector. */
const VERSION_LIMIT = 50;

/** True when the API answered 404: the requested entity does not exist in this project. */
function isNotFound(error: unknown): boolean {
  return isAxiosError(error) && error.response?.status === 404;
}

/** One step of in-panel exploration: a parameter and, optionally, which version to show. */
type LineageFocus = ProvenanceTarget;

interface ParameterLineagePanelProps extends ProvenanceTarget {
  /**
   * Hide the list of inputs while the panel shows the value it was opened on. A task result page
   * already lists the same values in its input parameter table; the dialog opened from a metric
   * has no such table and keeps them.
   */
  hideInputs?: boolean;
  /** Task result the panel sits on; its own link is left out. */
  currentTaskId?: string;
}

interface Graph {
  nodes: LineageNodeResponse[];
  edges: LineageEdgeResponse[];
}

/** What produced a value: the task name, or the kind of manual operation. */
function producerName(producer: LineageNodeResponse | null, version: ParameterVersionResponse) {
  const activity = producer?.activity;
  if (activity?.task_type === "manual_edit") return "Manual edit";
  if (activity?.task_type === "seed_import") return "Seed import";
  return activity?.task_name || version.task_name || "an unrecorded task";
}

/** Entities reached through the edges `pick` accepts, deduplicated and sorted by parameter. */
function linkedEntities(
  graph: Graph | undefined,
  pick: (edge: LineageEdgeResponse) => string | null,
): LineageNodeResponse[] {
  if (!graph) return [];
  const byId = new Map(graph.nodes.map((node) => [node.node_id, node]));
  const seen = new Set<string>();
  const result: LineageNodeResponse[] = [];
  for (const edge of graph.edges) {
    const id = pick(edge);
    if (!id || seen.has(id)) continue;
    const node = byId.get(id);
    if (!node || node.node_type !== "entity" || !node.entity) continue;
    seen.add(id);
    result.push(node);
  }
  return result.sort(
    (a, b) =>
      a.entity!.parameter_name.localeCompare(b.entity!.parameter_name) ||
      (a.entity!.qid ?? "").localeCompare(b.entity!.qid ?? "", undefined, { numeric: true }),
  );
}

/** Rows shown before the list folds behind a "Show all" button. */
const VISIBLE_ROWS = 8;

function EntityList({
  title,
  hint,
  nodes,
  loading,
  empty,
  onOpen,
}: {
  title: string;
  hint: string;
  nodes: LineageNodeResponse[];
  loading: boolean;
  empty: string;
  onOpen: (node: LineageNodeResponse) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const visible = expanded ? nodes : nodes.slice(0, VISIBLE_ROWS);
  return (
    <section aria-label={title}>
      <h4 className="text-xs font-medium text-base-content/60">
        {title}
        {!loading && ` (${nodes.length})`}
      </h4>
      <p className="text-xs text-base-content/50">{hint}</p>
      {loading ? (
        <div className="skeleton mt-1.5 h-8 w-full" />
      ) : nodes.length === 0 ? (
        <p className="mt-1.5 text-xs text-base-content/60">{empty}</p>
      ) : (
        <ul className="mt-1.5 divide-y divide-base-300 rounded-lg border border-base-300">
          {visible.map((node) => {
            const entity = node.entity!;
            return (
              <li key={node.node_id}>
                <button
                  type="button"
                  onClick={() => onOpen(node)}
                  className="flex w-full items-center gap-2 px-2.5 py-1.5 text-left text-xs hover:bg-base-200"
                >
                  <QubitTile qid={entity.qid ?? ""} />
                  <span className="min-w-0 flex-1 truncate font-medium">
                    {entity.parameter_name}
                  </span>
                  <span className="font-mono">
                    {formatParameterValue(entity.value, entity.unit)}
                  </span>
                  <span className="text-base-content/50">v{entity.version}</span>
                  <span className="hidden max-w-32 truncate text-base-content/50 sm:inline">
                    {entity.task_name}
                  </span>
                </button>
              </li>
            );
          })}
          {nodes.length > visible.length && (
            <li>
              <button
                type="button"
                className="btn btn-ghost btn-xs w-full rounded-t-none"
                onClick={() => setExpanded(true)}
              >
                Show all {nodes.length}
              </button>
            </li>
          )}
        </ul>
      )}
    </section>
  );
}

/**
 * Where one parameter value came from and what depends on it: the task that produced it, the
 * current values that task read, and the values derived from it. Rows open the same view for the
 * neighbouring value, so a chain can be followed in place; the full graph opens on demand.
 */
export function ParameterLineagePanel({
  parameterName,
  qid,
  entityId,
  executionId,
  chipId,
  hideInputs = false,
  currentTaskId,
}: ParameterLineagePanelProps) {
  const [trail, setTrail] = useState<LineageFocus[]>([
    { parameterName, qid, entityId, executionId, chipId: chipId || undefined },
  ]);
  const focus = trail[trail.length - 1];
  const [pickedEntityId, setPickedEntityId] = useState<string | null>(null);
  const [graphOpen, setGraphOpen] = useState(false);

  const {
    data: historyResponse,
    isLoading: isHistoryLoading,
    isError: isHistoryError,
  } = useGetParameterHistory(
    {
      parameter_name: focus.parameterName,
      qid: focus.qid,
      limit: VERSION_LIMIT,
      ...(focus.chipId ? { chip_id: focus.chipId } : {}),
    },
    { query: { enabled: !!focus.parameterName && !!focus.qid } },
  );
  const historyVersions = useMemo(() => historyResponse?.data?.versions ?? [], [historyResponse]);
  const historyHasRequestedEntity =
    !!focus.entityId && historyVersions.some((version) => version.entity_id === focus.entityId);

  // The history holds only the newest VERSION_LIMIT versions, so an older requested entity is
  // fetched on its own. A run named only by execution id cannot be fetched this way.
  const entityLookupEnabled =
    !!focus.entityId && !!historyResponse && !isHistoryLoading && !historyHasRequestedEntity;
  const {
    data: entityResponse,
    isLoading: isEntityLoading,
    isError: isEntityError,
    error: entityError,
  } = useGetProvenanceEntity(focus.entityId ?? "", {
    query: {
      enabled: entityLookupEnabled,
      retry: (failureCount, error) => !isNotFound(error) && failureCount < 2,
    },
  });
  const fetchedEntity = entityResponse?.data;
  // Ignore a response that belongs to another focus or names a different parameter or chip.
  const fetchedVersion =
    fetchedEntity &&
    fetchedEntity.entity_id === focus.entityId &&
    fetchedEntity.parameter_name === focus.parameterName &&
    (fetchedEntity.qid ?? "") === focus.qid &&
    (!focus.chipId || !fetchedEntity.chip_id || fetchedEntity.chip_id === focus.chipId)
      ? fetchedEntity
      : undefined;
  const entityLookupPending = entityLookupEnabled && isEntityLoading;
  const entityLookupFailed = entityLookupEnabled && isEntityError && !isNotFound(entityError);

  // Offer the fetched historical version in the selector alongside the loaded window.
  const versions = useMemo(
    () =>
      fetchedVersion && !historyVersions.some((v) => v.entity_id === fetchedVersion.entity_id)
        ? [...historyVersions, fetchedVersion]
        : historyVersions,
    [historyVersions, fetchedVersion],
  );
  const requestedVersion = pickedEntityId
    ? versions.find((version) => version.entity_id === pickedEntityId)
    : focus.entityId
      ? versions.find((version) => version.entity_id === focus.entityId)
      : focus.executionId
        ? versions.find((version) => version.execution_id === focus.executionId)
        : undefined;
  // Until the lookup settles, no version stands in, so the current lineage is not fetched.
  const version =
    entityLookupPending || entityLookupFailed ? undefined : (requestedVersion ?? versions[0]);
  const currentEntityId = version?.entity_id ?? "";
  // The caller named a version or run that neither the loaded window nor the entity lookup
  // resolved. The window is not known to be complete, so the panel does not claim the run
  // published nothing; it says the version is outside the loaded window and shows the current one.
  const requestedUnresolved =
    !!(focus.entityId || focus.executionId) && !pickedEntityId && !!version && !requestedVersion;
  // Inputs are redundant only while the panel shows the very version the host already lists.
  const inputsRedundant =
    hideInputs && trail.length === 1 && !pickedEntityId && !requestedUnresolved;

  const { data: lineageResponse, isLoading: isLineageLoading } = useGetProvenanceLineage(
    currentEntityId,
    { max_depth: DIRECT_HOPS },
    { query: { enabled: !!currentEntityId } },
  );
  const { data: impactResponse, isLoading: isImpactLoading } = useGetProvenanceImpact(
    currentEntityId,
    { max_depth: DIRECT_HOPS },
    { query: { enabled: !!currentEntityId } },
  );
  const lineage = lineageResponse?.data;
  const impact = impactResponse?.data;

  const producer = useMemo(() => {
    const edge = lineage?.edges.find(
      (candidate) =>
        candidate.relation_type === "wasGeneratedBy" && candidate.source_id === currentEntityId,
    );
    return edge ? (lineage?.nodes.find((node) => node.node_id === edge.target_id) ?? null) : null;
  }, [lineage, currentEntityId]);
  const inputs = useMemo(
    () =>
      linkedEntities(lineage, (edge) =>
        edge.relation_type === "wasDerivedFrom" && edge.source_id === currentEntityId
          ? edge.target_id
          : null,
      ),
    [lineage, currentEntityId],
  );
  const dependents = useMemo(
    () =>
      linkedEntities(impact, (edge) =>
        edge.relation_type === "wasDerivedFrom" && edge.target_id === currentEntityId
          ? edge.source_id
          : null,
      ),
    [impact, currentEntityId],
  );
  const enteredByHand =
    producer?.activity?.task_type === "manual_edit" ||
    producer?.activity?.task_type === "seed_import";

  const openEntity = (node: LineageNodeResponse) => {
    const entity = node.entity!;
    setPickedEntityId(null);
    setTrail((current) => [
      ...current,
      {
        parameterName: entity.parameter_name,
        qid: entity.qid ?? "",
        entityId: entity.entity_id,
        chipId: entity.chip_id || focus.chipId,
      },
    ]);
  };
  const goBack = () => {
    setPickedEntityId(null);
    setTrail((current) => (current.length > 1 ? current.slice(0, -1) : current));
  };
  const backButton = trail.length > 1 && (
    <button type="button" className="btn btn-ghost btn-xs -ml-2" onClick={goBack}>
      <ArrowLeft data-icon="inline-start" />
      Back to {trail[trail.length - 2].parameterName}
    </button>
  );

  if (isHistoryLoading || entityLookupPending) {
    return (
      <div className="flex justify-center py-8">
        <span className="loading loading-spinner" />
      </div>
    );
  }
  if (isHistoryError) {
    return (
      <p role="alert" className="text-sm text-base-content/60">
        Lineage could not be loaded.
      </p>
    );
  }
  if (entityLookupFailed) {
    return (
      <div className="space-y-2 text-sm">
        {backButton}
        <p role="alert" className="text-base-content/60">
          The requested version of {focus.parameterName} could not be loaded.
        </p>
      </div>
    );
  }
  if (!version) {
    return (
      <div className="space-y-2 text-sm">
        {backButton}
        <div className="flex items-center gap-2">
          <span className="font-medium">{focus.parameterName}</span>
          <QubitTile qid={focus.qid} />
        </div>
        <p className="text-base-content/60">
          No published version is recorded. A value appears here once a task writes it to the
          calibration database.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-4 text-sm">
      {backButton}

      <div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{version.parameter_name}</span>
          <QubitTile qid={version.qid ?? ""} />
          <span className="font-mono">{formatParameterValue(version.value, version.unit)}</span>
          {version.error ? (
            <span className="font-mono text-xs text-base-content/50">
              ±{formatParameterValue(version.error)}
            </span>
          ) : null}
          {versions.length > 1 ? (
            <select
              aria-label="Version"
              className="select select-bordered select-xs font-mono"
              value={currentEntityId}
              onChange={(event) => setPickedEntityId(event.target.value)}
            >
              {versions.map((candidate) => (
                <option key={candidate.entity_id} value={candidate.entity_id}>
                  v{candidate.version}
                  {candidate.valid_until ? "" : " (current)"}
                </option>
              ))}
            </select>
          ) : (
            <span className="badge badge-ghost badge-sm font-mono">v{version.version}</span>
          )}
        </div>
        {requestedUnresolved && (
          <p role="status" className="mt-1 text-xs text-base-content/60">
            The requested version is not among the latest {VERSION_LIMIT} versions loaded; showing
            the current version.
          </p>
        )}
        <p className="mt-1 text-xs text-base-content/60">
          Produced by{" "}
          <span className="font-medium text-base-content">{producerName(producer, version)}</span>{" "}
          on {formatDateTime(version.valid_from)}
          {version.valid_until ? `, replaced ${formatDateTime(version.valid_until)}` : ""}.
        </p>
        <div className="mt-2 flex flex-wrap gap-2">
          {version.task_id && version.task_id !== currentTaskId && (
            <AppLink
              href={`/task-results/${encodeURIComponent(version.task_id)}`}
              className="btn btn-ghost btn-xs"
            >
              <ExternalLink data-icon="inline-start" />
              Task result
            </AppLink>
          )}
          {version.chip_id && version.execution_id && (
            <AppLink
              href={`/execution/${encodeURIComponent(version.chip_id)}/${encodeURIComponent(version.execution_id)}`}
              className="btn btn-ghost btn-xs"
            >
              <ExternalLink data-icon="inline-start" />
              Execution
            </AppLink>
          )}
          <button type="button" className="btn btn-ghost btn-xs" onClick={() => setGraphOpen(true)}>
            <GitBranch data-icon="inline-start" />
            Full graph
          </button>
        </div>
      </div>

      {!inputsRedundant && (
        <EntityList
          title="Inputs"
          hint="Current values the producing task read."
          nodes={inputs}
          loading={isLineageLoading}
          empty={
            enteredByHand ? "Entered by hand, so there are no inputs." : "No inputs were recorded."
          }
          onOpen={openEntity}
        />
      )}
      <EntityList
        title="Depends on this value"
        hint="Values derived from it; re-run their tasks after changing it."
        nodes={dependents}
        loading={isImpactLoading}
        empty="Nothing has been derived from this value."
        onOpen={openEntity}
      />

      <LineageGraphDialog
        open={graphOpen}
        onClose={() => setGraphOpen(false)}
        entityId={currentEntityId}
        title={`${version.parameter_name} ${version.qid}`}
      />
    </div>
  );
}
