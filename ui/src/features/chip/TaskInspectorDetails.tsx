import { useId, useState, type ReactNode } from "react";

import { ChevronLeft, ChevronRight } from "lucide-react";

import { TaskFigure } from "@/components/charts/TaskFigure";
import { TaskWarningsPanel } from "@/components/ui/TaskWarnings";
import { CalibrationUpdateStatusBadge } from "@/features/metrics/ParametersTable";
import { formatParameterValue } from "@/lib/formatParameterValue";
import { formatDateTime } from "@/lib/utils/datetime";
import { formatSweepValue } from "@/lib/utils/task-parameters";
import type { TaskWarning } from "@/schemas";

import { hasTaskArtifactDownloads, TaskArtifactDownloads } from "./TaskArtifactDownloads";

/**
 * The fields of a task result the inspector reads. Both the `Task` embedded in a chip's task
 * results and the `TaskResultResponse` loaded by task ID satisfy it as they are.
 */
interface TaskInspectorResult {
  task_id?: string | null;
  status?: string;
  message?: string | null;
  figure_path?: string[] | null;
  json_figure_path?: string[] | null;
  raw_data_path?: string[] | null;
  input_parameters?: Record<string, unknown> | null;
  output_parameters?: Record<string, unknown> | null;
  run_parameters?: Record<string, unknown> | null;
  warnings?: readonly TaskWarning[];
  start_at?: string | null;
  end_at?: string | null;
  elapsed_time?: string | null;
}

interface TaskInspectorDetailsProps {
  /** Name of the task shown in the summary, such as "CheckRabi". */
  taskName: string;
  /** The result to describe, or null when the target has none for the task. */
  task: TaskInspectorResult | null;
  /** ID the figures belong to, passed to `TaskFigure`, such as "12" or "0-1". */
  figureId: string;
  /** Shown in the figure box while `task` has a figure whose path is not known yet. */
  figurePlaceholder?: ReactNode;
  /** Shown where the parameters and artifacts go while `task` does not carry them yet. */
  detailsNotice?: ReactNode;
}

const FIGURE_BOX_CLASS =
  "h-56 shrink-0 overflow-hidden rounded-field border border-base-300 bg-base-100";

/**
 * Details of one task result for a narrow side panel: timing, message, the result figures,
 * quality warnings, output parameters, and collapsed input and run parameters and artifacts.
 * It renders only data already on `task`; a host that is still loading some fills in the rest.
 */
export function TaskInspectorDetails({
  taskName,
  task,
  figureId,
  figurePlaceholder,
  detailsNotice,
}: TaskInspectorDetailsProps) {
  const outputsHeadingId = useId();
  const figurePaths = toPathList(task?.figure_path);
  const jsonFigurePaths = toPathList(task?.json_figure_path);
  const artifacts = {
    jsonFigurePaths,
    rawDataPaths: toPathList(task?.raw_data_path),
    imagePaths: figurePaths,
  };
  const duration = formatTaskDuration(task?.elapsed_time);
  const message = task?.message?.trim();
  const inputParameters = nonEmpty(task?.input_parameters);
  const outputParameters = nonEmpty(task?.output_parameters);
  const runParameters = nonEmpty(task?.run_parameters);
  const showArtifacts = hasTaskArtifactDownloads(artifacts);

  return (
    <>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
        <dt className="text-base-content/60">Task</dt>
        <dd className="truncate font-medium">{taskName}</dd>
        <dt className="text-base-content/60">Updated</dt>
        <dd className="tabular-nums" data-testid="inspector-updated">
          {task ? formatDateTime(task.end_at ?? task.start_at ?? null) : "No result"}
        </dd>
        {duration && (
          <>
            <dt className="text-base-content/60">Duration</dt>
            <dd className="tabular-nums" data-testid="inspector-duration">
              {duration}
            </dd>
          </>
        )}
      </dl>

      {message && <InspectorMessage message={message} failed={task?.status === "failed"} />}

      {figurePaths.length > 0 ? (
        <InspectorFigures
          // Each selection or result starts again at its first figure.
          key={`${figureId}:${task?.task_id ?? ""}`}
          figurePaths={figurePaths}
          jsonFigurePaths={jsonFigurePaths}
          figureId={figureId}
        />
      ) : figurePlaceholder ? (
        <div className={FIGURE_BOX_CLASS}>{figurePlaceholder}</div>
      ) : (
        <p className="rounded-field border border-dashed border-base-300 px-3 py-6 text-center text-xs text-base-content/60">
          {task ? "No figure for this result" : "No result for this task"}
        </p>
      )}

      {/* shrink-0 keeps overflow-hidden sections whole when a host lays these out as a
          height-capped flex column. */}
      <TaskWarningsPanel warnings={task?.warnings} className="shrink-0" />

      {detailsNotice}

      {outputParameters && (
        <section aria-labelledby={outputsHeadingId} className="min-w-0">
          <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
            <h3 id={outputsHeadingId} className="text-xs font-medium">
              Output parameters
            </h3>
            <CalibrationUpdateStatusBadge parameters={outputParameters} />
          </div>
          <InspectorParameterList parameters={outputParameters} label="Output parameters" />
        </section>
      )}

      {(inputParameters || runParameters || showArtifacts) && (
        <div className="flex min-w-0 flex-col gap-2">
          {inputParameters && (
            <InspectorSection title="Input parameters" count={Object.keys(inputParameters).length}>
              <InspectorParameterList parameters={inputParameters} label="Input parameters" />
            </InspectorSection>
          )}
          {runParameters && (
            <InspectorSection title="Run parameters" count={Object.keys(runParameters).length}>
              <InspectorParameterList parameters={runParameters} label="Run parameters" />
            </InspectorSection>
          )}
          {showArtifacts && (
            <InspectorSection title="Artifacts">
              <TaskArtifactDownloads {...artifacts} />
            </InspectorSection>
          )}
        </div>
      )}
    </>
  );
}

/** A figure path list, or a single legacy path, as a list without empty entries. */
function toPathList(path: string | readonly string[] | null | undefined): string[] {
  if (!path) return [];
  return (Array.isArray(path) ? path : [path]).filter(Boolean);
}

/**
 * The API's `H:MM:SS` elapsed time as `12s`, `1m 05s`, or `1h 02m 03s`. Any other text is shown
 * as is, and an empty value gives null.
 */
function formatTaskDuration(elapsed: string | null | undefined): string | null {
  if (!elapsed) return null;
  const match = /^(\d+):(\d{2}):(\d{2})$/.exec(elapsed.trim());
  if (!match) return elapsed;
  const [hours, minutes, seconds] = match.slice(1).map(Number);
  const pad = (value: number) => String(value).padStart(2, "0");
  if (hours > 0) return `${hours}h ${pad(minutes)}m ${pad(seconds)}s`;
  if (minutes > 0) return `${minutes}m ${pad(seconds)}s`;
  return `${seconds}s`;
}

interface InspectorFiguresProps {
  figurePaths: string[];
  jsonFigurePaths: string[];
  figureId: string;
}

/**
 * The result figures, one at a time with a `1 / N` switcher when there are several. The parent
 * keys this on the selection, so stepping to another qubit or result starts at the first figure.
 */
function InspectorFigures({ figurePaths, jsonFigurePaths, figureId }: InspectorFiguresProps) {
  const [requestedIndex, setIndex] = useState(0);
  const count = figurePaths.length;
  // A refreshed result can carry fewer figures than the one the index was chosen on.
  const index = Math.min(requestedIndex, count - 1);

  return (
    <div className="flex shrink-0 flex-col gap-2">
      <div className={FIGURE_BOX_CLASS}>
        <TaskFigure
          path={figurePaths[index]}
          // The interactive figure at the same index as the image shown.
          jsonFigurePath={jsonFigurePaths[index] ?? null}
          qid={figureId}
          className="h-full w-full"
          fit
        />
      </div>
      {count > 1 && (
        <div className="flex items-center justify-between gap-2" role="group" aria-label="Figures">
          <button
            type="button"
            className="btn btn-ghost btn-xs btn-square"
            aria-label="Previous figure"
            disabled={index === 0}
            onClick={() => setIndex(index - 1)}
          >
            <ChevronLeft className="size-4" aria-hidden="true" />
          </button>
          <span className="text-xs text-base-content/70 tabular-nums" aria-live="polite">
            Figure {index + 1} / {count}
          </span>
          <button
            type="button"
            className="btn btn-ghost btn-xs btn-square"
            aria-label="Next figure"
            disabled={index === count - 1}
            onClick={() => setIndex(index + 1)}
          >
            <ChevronRight className="size-4" aria-hidden="true" />
          </button>
        </div>
      )}
    </div>
  );
}

/** The task's message, tinted as an error when the task failed. */
function InspectorMessage({ message, failed }: { message: string; failed: boolean }) {
  return (
    <p
      data-testid="inspector-message"
      className={`rounded-field border px-3 py-2 text-xs break-words whitespace-pre-wrap ${
        failed
          ? "border-error/30 bg-error/10 text-base-content"
          : "border-base-300 bg-base-200/60 text-base-content/80"
      }`}
    >
      {message}
    </p>
  );
}

interface ParameterRow {
  name: string;
  value: string;
  description: string | null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function formatRawValue(value: unknown, valueType: unknown): string {
  const sweep = formatSweepValue(valueType, value);
  if (sweep !== null) return sweep;
  if (typeof value === "object" && value !== null) return JSON.stringify(value);
  return formatParameterValue(value);
}

/** `value ± error unit` for a parameter entry, or the bare value when it carries no metadata. */
function parameterRow(name: string, entry: unknown): ParameterRow {
  if (!isRecord(entry) || !("value" in entry)) {
    return { name, value: formatRawValue(entry, undefined), description: null };
  }
  const { value, value_type: valueType, error, unit, description } = entry;
  let text = formatRawValue(value, valueType);
  // A zero error means none was estimated, matching the task detail modal.
  if (typeof error === "number" && error !== 0) text += ` ± ${formatParameterValue(error)}`;
  if (typeof unit === "string" && unit.length > 0) text += ` ${unit}`;
  return {
    name,
    value: text,
    description: typeof description === "string" && description.length > 0 ? description : null,
  };
}

/** A parameter map with at least one entry, or null so empty groups are omitted. */
function nonEmpty(
  parameters: Record<string, unknown> | null | undefined,
): Record<string, unknown> | null {
  return parameters && Object.keys(parameters).length > 0 ? parameters : null;
}

/** Compact name and value rows for the narrow inspector, one parameter per row. */
function InspectorParameterList({
  parameters,
  label,
}: {
  parameters: Record<string, unknown>;
  label: string;
}) {
  const rows = Object.entries(parameters).map(([name, entry]) => parameterRow(name, entry));
  return (
    <dl aria-label={label} className="flex flex-col divide-y divide-base-300 text-xs">
      {rows.map((row) => (
        <div key={row.name} className="flex min-w-0 items-baseline justify-between gap-3 py-1">
          <dt className="min-w-0 truncate text-base-content/70" title={row.description ?? row.name}>
            {row.name}
          </dt>
          <dd className="max-w-[60%] text-right font-mono tabular-nums break-all">{row.value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** A collapsed-by-default section of the inspector, such as the input parameters. */
function InspectorSection({
  title,
  count,
  children,
}: {
  title: string;
  count?: number;
  children: ReactNode;
}) {
  return (
    <details className="collapse collapse-arrow min-w-0 rounded-field border border-base-300 bg-base-100">
      <summary className="collapse-title flex min-h-0 items-center gap-2 px-3 py-2 text-xs font-medium">
        {title}
        {count !== undefined && (
          <span className="badge badge-ghost badge-xs tabular-nums">{count}</span>
        )}
      </summary>
      <div className="collapse-content min-w-0 px-3 pb-2 text-xs">{children}</div>
    </details>
  );
}
