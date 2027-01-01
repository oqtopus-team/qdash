import { AppLink } from "@/components/ui/AppLink";
import { zodResolver } from "@hookform/resolvers/zod";
import { type FieldErrors, useForm } from "react-hook-form";
import { type FormEvent, useCallback, useEffect, useId, useMemo, useRef, useState } from "react";

import { useQueryClient } from "@tanstack/react-query";
import { ExternalLink, LockKeyhole, Play, RefreshCw, RotateCcw } from "lucide-react";

import type { ExecutionResponseDetail, TaskInfo, TaskResultResponse } from "@/schemas";

import { getChipCoupling, getChipQubit, useListChips } from "@/client/chip/chip";
import { getGetExecutionLockStatusQueryKey, useGetExecution } from "@/client/execution/execution";
import { TaskFigure } from "@/components/charts/TaskFigure";
import { TaskResultFigure } from "@/features/task-results/TaskResultFigure";
import { ExecutionTaskProgress } from "@/features/execution/ExecutionTaskProgress";
import { ParametersTable } from "@/features/metrics/ParametersTable";
import { SelectedLabel } from "@/components/ui/SelectedLabel";
import { useToast } from "@/components/ui/Toast";
import { useExecutionAvailability } from "@/hooks/useExecutionAvailability";
import { useSearchTextInput } from "@/hooks/url-state/useSearchTextInput";
import { CLEARED_TASK_RUN, useTasksUrlState } from "@/hooks/url-state/useTasksUrlState";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import { getProjectId } from "@/lib/auth/session";
import { invalidateExecutions, invalidateTaskResults } from "@/lib/browse/invalidation";
import { isExecutionInProgress, isExecutionTerminal } from "@/lib/executionStatus";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import { sortChipsByDefaultPriority } from "@/lib/utils/chips";
import {
  convertSweep,
  getTaskParameterUiGroup,
  isSweepFormType,
  isSweepValueType,
  type SweepFormType,
} from "@/lib/utils/task-parameters";
import { SweepParameterField, sweepFieldValue } from "./SweepParameterField";
import { buildTaskPrefill } from "./task-prefill";
import {
  buildTaskRunDefaults,
  buildTaskRunSchema,
  type TaskRunInput,
  type TaskRunOutput,
} from "./taskRunSchema";

interface TaskWorkbenchProps {
  task: TaskInfo;
  backend: string;
  sourceTask?: TaskResultResponse;
}

function badgeClass(status?: string | null) {
  if (status === "completed") return "badge-success";
  if (status === "failed") return "badge-error";
  if (status === "cancelled" || status === "cancelling") return "badge-neutral";
  if (status === "running") return "badge-info";
  return "badge-warning";
}

/** Configures and starts a task execution and displays its results. */
export function TaskWorkbench({ task, backend, sourceTask }: TaskWorkbenchProps) {
  const runDisabledReasonId = useId();
  const toast = useToast();
  const queryClient = useQueryClient();
  const { data: chipsData } = useListChips();
  const chips = useMemo(
    () => sortChipsByDefaultPriority(chipsData?.data?.chips ?? []),
    [chipsData?.data?.chips],
  );
  const defaultChipId = chips[0]?.chip_id ?? "";

  const {
    search: {
      chip: chipIdQuery,
      target: targetQuery,
      execution: executionIdQuery,
      executionChip: submittedChipIdQuery,
      executionTarget: submittedTargetQuery,
    },
    update: updateSearch,
  } = useTasksUrlState();
  const chipId = sourceTask ? (sourceTask.chip_id ?? "") : (chipIdQuery ?? "");
  // The target the user sees, even before the router has written it to the URL.
  const targetInput = useSearchTextInput(
    sourceTask ? sourceTask.qid : (targetQuery ?? ""),
    (next) => updateSearch({ target: next }),
  );
  const target = targetInput.value;
  const executionId = executionIdQuery ?? "";
  const submittedChipId = submittedChipIdQuery ?? "";
  const submittedTarget = submittedTargetQuery ?? "";
  const [isReloadingInputs, setIsReloadingInputs] = useState(false);
  const previousTask = useRef(`${backend}:${task.name}`);
  const initializedTask = useRef<string | null>(null);
  const prefill = useMemo(() => buildTaskPrefill(task, sourceTask), [task, sourceTask]);
  const schema = useMemo(() => buildTaskRunSchema(task), [task]);
  const {
    register,
    getValues,
    handleSubmit,
    reset,
    setValue,
    trigger,
    watch,
    formState: { errors, isSubmitted, isSubmitting: isStarting },
  } = useForm<TaskRunInput, unknown, TaskRunOutput>({
    resolver: zodResolver(schema),
    defaultValues: buildTaskRunDefaults(task, prefill),
    shouldFocusError: false,
  });
  const isSubmitLocked = useRef(false);
  const runs = watch("runs");
  const updateCalibrationParameters = watch("updateCalibrationParameters");
  const availability = useExecutionAvailability(
    { parameters: { chip_id: chipId, qid: target.trim() } },
    Boolean(chipId && target.trim() && task.enabled),
  );

  useEffect(() => {
    if (!sourceTask && !chipIdQuery && defaultChipId) updateSearch({ chip: defaultChipId });
  }, [sourceTask, chipIdQuery, defaultChipId, updateSearch]);

  useEffect(() => {
    const formKey = JSON.stringify([
      backend,
      task.name,
      sourceTask?.task_id ?? "",
      Object.keys(task.input_parameters ?? {}),
      Object.keys(task.run_parameters ?? {}),
    ]);
    if (initializedTask.current === formKey) return;
    initializedTask.current = formKey;
    reset(buildTaskRunDefaults(task, prefill));
    const taskKey = `${backend}:${task.name}`;
    if (previousTask.current !== taskKey) {
      updateSearch({ target: undefined, ...CLEARED_TASK_RUN });
      previousTask.current = taskKey;
    }
  }, [backend, reset, sourceTask, prefill, task, updateSearch]);

  const {
    data: executionResponse,
    error: executionQueryError,
    isError: executionError,
  } = useGetExecution(executionId, undefined, {
    query: {
      enabled: executionId.length > 0,
      refetchInterval: (query) => {
        const status = (query.state.data?.data as ExecutionResponseDetail | undefined)?.status;
        return isExecutionTerminal(status) ? false : 2000;
      },
    },
  });
  const isExecutionPendingCreation =
    (executionQueryError as { response?: { status?: number } } | null)?.response?.status === 404;

  const execution = executionResponse?.data as ExecutionResponseDetail | undefined;
  const isExecutionActive =
    isStarting ||
    (executionId.length > 0 && (!execution || isExecutionInProgress(execution.status)));
  const runDisabledReason = (() => {
    if (!task.enabled) return `This task is not enabled for the ${backend} backend.`;
    if (isStarting) return "Starting this task…";
    if (isExecutionActive) {
      if (executionError && !isExecutionPendingCreation)
        return "Unable to confirm the previous execution status. Reload the page to check again.";
      return "Waiting for this execution to finish before starting another run.";
    }
    if (!chipId) return "Select a chip to run this task.";
    if (!target.trim()) return "Enter a qubit or coupling to run this task.";
    if (isReloadingInputs) return "Reloading inputs and checking hardware availability…";
    return availability.disabledReason;
  })();
  const showHardwareConflict =
    availability.isConflict && runDisabledReason === availability.disabledReason;
  const isRunInProgress = isExecutionActive && (!executionError || isExecutionPendingCreation);
  const runLabel =
    execution?.status === "cancelling"
      ? "Cancelling…"
      : isStarting || (isRunInProgress && execution?.status !== "running")
        ? "Starting…"
        : isRunInProgress
          ? "Running…"
          : "Run task";
  const resultTasks = useMemo(
    () =>
      (execution?.task ?? []).filter(
        (result) =>
          result.name === task.name && (!submittedTarget || result.qid === submittedTarget),
      ),
    [execution?.task, submittedTarget, task.name],
  );
  const resultTask = resultTasks[resultTasks.length - 1];

  // The lists, and the source result with its linked runs, follow the run until it ends: they
  // reload when it starts and whenever its status or its result moves on.
  const sourceTaskId = sourceTask?.task_id;
  const invalidateRun = useCallback(
    (projectId: string | null, runExecutionId: string) =>
      Promise.all([
        invalidateExecutions(queryClient, projectId, runExecutionId),
        invalidateTaskResults(queryClient, projectId, sourceTaskId),
      ]),
    [queryClient, sourceTaskId],
  );
  const followedRun = useRef<{ executionId: string; projectId: string | null; progress: string }>(
    null,
  );
  const progress =
    execution &&
    [execution.status, resultTask?.task_id, resultTask?.status].map((part) => part ?? "").join(":");
  useEffect(() => {
    if (!progress) return;
    const previous = followedRun.current;
    if (previous?.executionId !== executionId) {
      // A run opened from the URL: what is on screen was loaded with it.
      followedRun.current = { executionId, projectId: getProjectId(), progress };
      return;
    }
    if (previous.progress === progress) return;
    followedRun.current = { ...previous, progress };
    void invalidateRun(previous.projectId, executionId);
  }, [executionId, invalidateRun, progress]);

  const figures: string[] = Array.isArray(resultTask?.figure_path)
    ? resultTask.figure_path
    : resultTask?.figure_path
      ? [resultTask.figure_path]
      : [];
  const jsonFigures: string[] = Array.isArray(resultTask?.json_figure_path)
    ? resultTask.json_figure_path
    : resultTask?.json_figure_path
      ? [resultTask.json_figure_path]
      : [];

  /** Starts an execution with validated overrides. */
  const handleRun = async (values: TaskRunOutput) => {
    if (runDisabledReason) return;
    const requestedTarget = target.trim();
    const projectId = getProjectId();
    try {
      const response = await AXIOS_INSTANCE.post(
        `/tasks/${encodeURIComponent(task.name)}/execute`,
        {
          chip_id: chipId,
          qid: requestedTarget,
          backend_name: backend,
          input_parameter_overrides: values.inputParameterOverrides,
          run_parameter_overrides: values.runParameterOverrides,
          reconfigure: values.reconfigure,
          update_calibration_parameters: values.updateCalibrationParameters,
          update_params: false,
          ...(sourceTask ? { source_task_id: sourceTask.task_id } : {}),
        },
      );
      updateSearch({
        execution: response.data.execution_id,
        executionChip: chipId,
        executionTarget: requestedTarget,
      });
      followedRun.current = {
        executionId: response.data.execution_id,
        projectId,
        progress: "started",
      };
      void invalidateRun(projectId, response.data.execution_id);
      toast.success(`${task.name} started`);
    } catch (error: unknown) {
      toast.error(getApiErrorMessage(error, "Failed to start task"));
    } finally {
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: getGetExecutionLockStatusQueryKey(),
        }),
        queryClient.invalidateQueries({ queryKey: ["execution-availability"] }),
      ]);
    }
  };

  /** Names the first invalid parameter and reveals it, even inside a collapsed group. */
  const handleInvalid = (form: HTMLFormElement, formErrors: FieldErrors<TaskRunInput>) => {
    const values = getValues();
    const inputIndex = values.inputs.findIndex((_, index) => formErrors.inputs?.[index]?.value);
    const runIndex = values.runs.findIndex((_, index) => formErrors.runs?.[index]?.value);
    const [fieldKey, name] =
      inputIndex >= 0
        ? [`input-${inputIndex}`, values.inputs[inputIndex]?.name]
        : runIndex >= 0
          ? [`run-${runIndex}`, values.runs[runIndex]?.name]
          : [null, undefined];
    toast.error(
      name ? `Fix ${name} before running` : "Fix the highlighted parameters before running",
    );
    if (!fieldKey) return;
    const field = form.querySelector<HTMLElement>(`[data-task-run-field="${fieldKey}"]`);
    const group = field?.closest("details");
    if (group) group.open = true;
    const control =
      field?.querySelector<HTMLElement>("input:not([disabled])") ??
      field?.querySelector<HTMLElement>("select:not([disabled])");
    control?.focus();
  };

  /** Submits the run form once at a time while Run is enabled. */
  const handleFormSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (runDisabledReason || isSubmitLocked.current) return;
    isSubmitLocked.current = true;
    const form = event.currentTarget;
    void handleSubmit(handleRun, (formErrors) => handleInvalid(form, formErrors))(event).finally(
      () => {
        isSubmitLocked.current = false;
      },
    );
  };

  /** Revalidates a sweep after its type or arguments change. */
  const revalidateSweep = (index: number) => {
    if (isSubmitted) void trigger(`runs.${index}.value`);
  };

  /** Converts the current sweep when its type changes. */
  const handleSweepTypeChange = (index: number, type: SweepFormType) => {
    const field = runs[index];
    if (isSweepFormType(field.type) && field.type !== type) {
      const converted = convertSweep(
        field.type,
        sweepFieldValue(field.type, field.parts, field.value),
        type,
      );
      if (type === "list")
        setValue(`runs.${index}.value`, converted === null ? "" : JSON.stringify(converted));
      else if (converted !== null) setValue(`runs.${index}.parts`, converted.map(String));
    }
    setValue(`runs.${index}.type`, type);
    revalidateSweep(index);
  };

  /** Reloads current calibration values into the input fields. */
  const handleReloadInputParameters = async () => {
    if (!chipId || !target.trim()) return;
    setIsReloadingInputs(true);
    const availabilityCheck = availability.refetch();
    try {
      const qid = target.trim();
      const isCoupling = task.task_type === "coupling" || qid.includes("-");
      let calibrationSources: Record<string, Record<string, unknown>>;
      if (isCoupling) {
        const [controlQid, targetQid] = qid.split("-", 2);
        if (!controlQid || !targetQid) throw new Error("Coupling target must be control-target");
        const [controlResponse, targetResponse, couplingResponse] = await Promise.all([
          getChipQubit(chipId, controlQid),
          getChipQubit(chipId, targetQid),
          getChipCoupling(chipId, qid),
        ]);
        calibrationSources = {
          control: controlResponse.data.data ?? {},
          target: targetResponse.data.data ?? {},
          coupling: couplingResponse.data.data ?? {},
          self: couplingResponse.data.data ?? {},
        };
      } else {
        const response = await getChipQubit(chipId, qid);
        calibrationSources = { self: response.data.data ?? {} };
      }
      let loadedCount = 0;
      const loadedValues = Object.fromEntries(
        Object.entries(task.input_parameters ?? {}).map(([name, parameter]) => {
          const role = String(parameter.qid_role || "self");
          const lookupName = String(parameter.parameter_name || name);
          const primarySource = calibrationSources[role] ?? calibrationSources.self ?? {};
          const couplingFallback = calibrationSources.coupling ?? {};
          const resolution = String(parameter.resolution ?? "database_required");
          let stored: unknown;
          if (resolution !== "default_only") {
            stored = Object.prototype.hasOwnProperty.call(primarySource, lookupName)
              ? primarySource[lookupName]
              : couplingFallback[lookupName];
          }
          let value =
            stored && typeof stored === "object" && "value" in stored
              ? (stored as { value?: unknown }).value
              : stored;
          if (value === null || value === undefined) value = parameter.default_value;
          if (value === null || value === undefined) {
            if (sourceTask && resolution !== "database_optional") {
              throw new Error(`No current value found for ${name}`);
            }
            return [name, ""];
          }
          loadedCount += 1;
          return [name, Array.isArray(value) ? JSON.stringify(value) : String(value)];
        }),
      );
      Object.keys(task.input_parameters ?? {}).forEach((name, index) =>
        setValue(`inputs.${index}.value`, loadedValues[name] ?? "", {
          shouldValidate: isSubmitted,
        }),
      );
      if (loadedCount > 0) {
        toast.success(
          `Loaded ${loadedCount} current input parameter${loadedCount === 1 ? "" : "s"}`,
        );
      } else {
        toast.error("No current input parameter values were found for this target");
      }
    } catch (error: unknown) {
      toast.error(getApiErrorMessage(error, "Failed to load current input parameters"));
    } finally {
      await availabilityCheck;
      setIsReloadingInputs(false);
    }
  };

  const inputParameterEntries = Object.entries(task.input_parameters ?? {});
  const regularInputParameterEntries: typeof inputParameterEntries = [];
  const groupedInputParameterEntries = new Map<
    string,
    { collapsed: boolean; entries: typeof inputParameterEntries }
  >();
  for (const entry of inputParameterEntries) {
    const group = getTaskParameterUiGroup(entry[1]);
    if (!group) {
      regularInputParameterEntries.push(entry);
      continue;
    }
    const existing = groupedInputParameterEntries.get(group.name);
    if (existing) {
      existing.entries.push(entry);
    } else {
      groupedInputParameterEntries.set(group.name, {
        collapsed: group.collapsed,
        entries: [entry],
      });
    }
  }
  /** Renders an input override in its definition order. */
  const renderInputParameterField = ([name, parameter]: (typeof inputParameterEntries)[number]) => {
    const index = inputParameterEntries.findIndex(([key]) => key === name);
    const error = errors.inputs?.[index]?.value?.message;
    const errorId = `${runDisabledReasonId}-input-${index}-error`;
    return (
      <label key={name} className="form-control min-w-0" data-task-run-field={`input-${index}`}>
        <span className="label-text mb-1 flex min-w-0 items-start justify-between gap-2">
          <span className="min-w-0 break-words">{name}</span>
          <span className="max-w-[45%] shrink-0 break-all text-right text-base-content/40">
            {String(parameter.unit ?? "")}
          </span>
        </span>
        <input
          className={`input input-sm input-bordered font-mono ${error ? "input-error" : ""}`}
          {...register(`inputs.${index}.value`)}
          aria-invalid={Boolean(error)}
          aria-describedby={error ? errorId : undefined}
          disabled={parameter.user_override === "forbidden"}
          placeholder="Use current value"
        />
        {error && (
          <span id={errorId} role="alert" className="mt-1 break-words text-xs text-error">
            {error}
          </span>
        )}
        {Boolean(parameter.description) && (
          <span className="mt-1 break-words text-xs text-base-content/45">
            {String(parameter.description)}
          </span>
        )}
      </label>
    );
  };

  return (
    <div className="h-full overflow-y-auto bg-base-200 p-3 sm:p-4">
      <div className="w-full space-y-4">
        <div className="flex min-w-0 flex-col justify-between gap-3 sm:flex-row sm:items-start">
          <div className="min-w-0">
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <h1 className="min-w-0 break-words text-xl font-medium">{task.name}</h1>
              <span className="badge badge-outline max-w-full truncate">
                {task.task_type || "task"}
              </span>
            </div>
            <p className="mt-1 max-w-3xl break-words text-sm text-base-content/60">
              {task.description ||
                "Run this calibration task directly without creating a workflow."}
            </p>
          </div>
        </div>

        {sourceTask && (
          <div className="alert alert-info text-sm">
            <div>
              Using the current task definition with matching values from a previous result.
              <AppLink
                className="link ml-2"
                href={`/task-results/${encodeURIComponent(sourceTask.task_id)}`}
              >
                View source result
              </AppLink>
            </div>
          </div>
        )}
        {sourceTask && prefill.skipped.length > 0 && (
          <div role="status" className="alert alert-warning text-sm">
            Historical parameters not applied because they are missing or incompatible with the
            current definition: {prefill.skipped.join(", ")}. Unfilled fields use the current task
            defaults or calibration values.
          </div>
        )}

        <div className="grid items-start gap-4 lg:grid-cols-[300px_minmax(0,1fr)]">
          <section className="min-w-0 rounded-box border border-base-300 bg-base-100 p-4 shadow-sm">
            <form onSubmit={handleFormSubmit} className="flex min-w-0 flex-col gap-4">
              <h2 className="text-sm font-medium">Setup</h2>
              <div className="grid gap-3">
                <label className="form-control min-w-0">
                  <span className="label-text mb-1">Chip</span>
                  <select
                    className="select select-bordered w-full"
                    value={chipId}
                    disabled={Boolean(sourceTask)}
                    onChange={(event) => updateSearch({ chip: event.target.value })}
                  >
                    <SelectedLabel />
                    <option value="" disabled>
                      Select a chip
                    </option>
                    {chips.map((chip) => (
                      <option key={chip.chip_id} value={chip.chip_id}>
                        {chip.chip_id}
                      </option>
                    ))}
                    {sourceTask && !chips.some((chip) => chip.chip_id === chipId) && (
                      <option value={chipId}>{chipId}</option>
                    )}
                  </select>
                </label>
                <label className="form-control min-w-0">
                  <span className="label-text mb-1">Qubit or coupling</span>
                  <input
                    className="input input-bordered w-full"
                    {...targetInput}
                    disabled={isExecutionActive || Boolean(sourceTask)}
                    placeholder="e.g. 0 or 0-1"
                  />
                </label>
              </div>

              {Object.keys(task.input_parameters ?? {}).length > 0 && (
                <div>
                  <div className="mb-2 flex min-w-0 items-start justify-between gap-2">
                    <div className="min-w-0">
                      <h3 className="text-xs font-medium text-base-content/60">
                        Input parameter overrides
                      </h3>
                      <p className="break-words text-xs text-base-content/50">
                        Leave blank to use the current calibration value.
                      </p>
                    </div>
                    <button
                      type="button"
                      className="btn btn-ghost btn-xs shrink-0"
                      onClick={handleReloadInputParameters}
                      disabled={!chipId || !target.trim() || isReloadingInputs}
                      title="Reload current values from the calibration database"
                    >
                      {isReloadingInputs ? (
                        <span
                          data-icon="inline-start"
                          className="loading loading-spinner loading-xs"
                        />
                      ) : (
                        <RefreshCw data-icon="inline-start" />
                      )}
                      Reload
                    </button>
                  </div>
                  <div className="max-h-64 space-y-3 overflow-y-auto rounded-lg border border-base-300 p-3">
                    <div className="grid gap-3">
                      {regularInputParameterEntries.map(renderInputParameterField)}
                    </div>
                    {[...groupedInputParameterEntries.entries()].map(([groupName, group]) => (
                      <details
                        key={groupName}
                        className="collapse collapse-arrow rounded-lg border border-base-300 bg-base-100"
                        open={!group.collapsed}
                      >
                        <summary className="collapse-title min-h-0 px-3 py-2 text-xs font-medium">
                          <span className="flex items-center gap-2">
                            {groupName}
                            <span className="badge badge-xs badge-ghost">
                              {group.entries.length}
                            </span>
                          </span>
                        </summary>
                        <div className="collapse-content px-3 pb-3">
                          <div className="grid gap-3 pt-1">
                            {group.entries.map(renderInputParameterField)}
                          </div>
                        </div>
                      </details>
                    ))}
                  </div>
                </div>
              )}

              {Object.keys(task.run_parameters ?? {}).length > 0 && (
                <div>
                  <h3 className="mb-2 text-xs font-medium text-base-content/60">Run parameters</h3>
                  <div className="grid max-h-80 gap-3 overflow-y-auto rounded-lg border border-base-300 p-3">
                    {Object.entries(task.run_parameters ?? {}).map(([name, parameter], index) =>
                      isSweepValueType(parameter.value_type) ? (
                        <div key={name} className="min-w-0" data-task-run-field={`run-${index}`}>
                          <SweepParameterField
                            name={name}
                            unit={String(parameter.unit ?? "")}
                            description={String(parameter.description ?? "")}
                            declaredType={parameter.value_type}
                            type={runs[index]?.type ?? parameter.value_type}
                            parts={runs[index]?.parts ?? ["", "", ""]}
                            listValue={runs[index]?.value ?? ""}
                            error={errors.runs?.[index]?.value?.message}
                            errorId={`${runDisabledReasonId}-run-${index}-error`}
                            onTypeChange={(type) => handleSweepTypeChange(index, type)}
                            onPartChange={(partIndex, value) => {
                              setValue(`runs.${index}.parts.${partIndex}`, value);
                              revalidateSweep(index);
                            }}
                            onListChange={(value) =>
                              setValue(`runs.${index}.value`, value, {
                                shouldValidate: isSubmitted,
                              })
                            }
                          />
                        </div>
                      ) : (
                        <label
                          key={name}
                          className="form-control min-w-0"
                          data-task-run-field={`run-${index}`}
                        >
                          <span className="label-text mb-1 flex min-w-0 items-start justify-between gap-2">
                            <span className="min-w-0 break-words">{name}</span>
                            <span className="max-w-[45%] shrink-0 break-all text-right text-base-content/40">
                              {String(parameter.unit ?? "")}
                            </span>
                          </span>
                          <input
                            className={`input input-sm input-bordered font-mono ${errors.runs?.[index]?.value ? "input-error" : ""}`}
                            {...register(`runs.${index}.value`)}
                            aria-invalid={Boolean(errors.runs?.[index]?.value)}
                            aria-describedby={
                              errors.runs?.[index]?.value
                                ? `${runDisabledReasonId}-run-${index}-error`
                                : undefined
                            }
                          />
                          {errors.runs?.[index]?.value?.message && (
                            <span
                              id={`${runDisabledReasonId}-run-${index}-error`}
                              role="alert"
                              className="mt-1 break-words text-xs text-error"
                            >
                              {errors.runs[index]?.value?.message}
                            </span>
                          )}
                          {Boolean(parameter.description) && (
                            <span className="mt-1 break-words text-xs text-base-content/45">
                              {String(parameter.description)}
                            </span>
                          )}
                        </label>
                      ),
                    )}
                  </div>
                </div>
              )}

              <label className="choice-field gap-3">
                <input type="checkbox" className="toggle toggle-sm" {...register("reconfigure")} />
                <span className="min-w-0 break-words">
                  <span className="block break-words text-sm font-medium">
                    Reconfigure hardware first
                  </span>
                  <span className="block break-words text-xs text-base-content/50">
                    Apply the current calibration configuration before running the task.
                  </span>
                </span>
              </label>

              <label className="choice-field gap-3">
                <input
                  type="checkbox"
                  className="toggle toggle-sm toggle-success"
                  {...register("updateCalibrationParameters")}
                />
                <span className="min-w-0 break-words">
                  <span className="block break-words text-sm font-medium">
                    Update calibration values
                  </span>
                  <span className="block break-words text-xs text-base-content/50">
                    Make this run&apos;s validated outputs the current calibration values, update
                    mapped YAML files, and push to GitHub when integration is enabled. When off, the
                    run is still saved in task history.
                  </span>
                </span>
              </label>

              {updateCalibrationParameters && (
                <div className="alert alert-warning py-2 text-xs">
                  This run can change the calibration values used by later tasks.
                </div>
              )}

              {runDisabledReason && (
                <div
                  id={runDisabledReasonId}
                  role={showHardwareConflict ? "alert" : "status"}
                  className={
                    showHardwareConflict
                      ? "alert alert-warning alert-soft sm:alert-horizontal p-3 text-xs"
                      : "rounded-lg bg-base-200 p-3 text-xs text-base-content/70"
                  }
                >
                  {showHardwareConflict && <LockKeyhole size={16} aria-hidden="true" />}
                  <span>{runDisabledReason}</span>
                </div>
              )}

              <button
                className="btn btn-primary"
                type="submit"
                disabled={Boolean(runDisabledReason)}
                aria-describedby={runDisabledReason ? runDisabledReasonId : undefined}
                title={runDisabledReason ?? "Run task"}
              >
                {isStarting || isRunInProgress ? (
                  <span
                    data-icon="inline-start"
                    className="loading loading-spinner loading-sm"
                    aria-hidden="true"
                  />
                ) : (
                  <Play data-icon="inline-start" />
                )}
                {runLabel}
              </button>
            </form>
          </section>

          <section className="min-h-[38rem] min-w-0 rounded-box border border-base-300 bg-base-100 p-4 shadow-sm sm:p-5">
            <div className="flex min-h-[34rem] min-w-0 flex-col gap-4">
              <div className="flex items-center justify-between gap-3">
                <h2 className="text-sm font-medium">Results</h2>
                {execution && (
                  <span className={`badge ${badgeClass(execution.status)}`}>
                    {execution.status}
                  </span>
                )}
              </div>

              {!executionId ? (
                <div className="flex flex-1 flex-col items-center justify-center text-center text-base-content/40">
                  <Play className="mb-3 h-12 w-12 opacity-25" />
                  <p className="font-medium">No execution yet</p>
                  <p className="mt-1 text-sm">Configure the target and run parameters to start.</p>
                </div>
              ) : executionError && !isExecutionPendingCreation ? (
                <div className="alert alert-error">Failed to load the execution result.</div>
              ) : !execution ? (
                <div className="flex flex-1 items-center justify-center gap-3">
                  <span className="loading loading-spinner loading-md" />
                  <span>
                    {isExecutionPendingCreation
                      ? "Waiting for the worker to create the execution…"
                      : "Starting execution…"}
                  </span>
                </div>
              ) : (
                <div className="space-y-4">
                  <div className="grid grid-cols-2 gap-2 rounded-lg bg-base-200 p-3 text-sm sm:grid-cols-4">
                    <div className="min-w-0">
                      <div className="text-xs text-base-content/45">Target</div>
                      <div className="truncate font-mono font-medium" title={submittedTarget}>
                        {submittedTarget}
                      </div>
                    </div>
                    <div className="min-w-0">
                      <div className="text-xs text-base-content/45">Task</div>
                      <div className="truncate font-medium">{task.name}</div>
                    </div>
                    <div className="min-w-0">
                      <div className="text-xs text-base-content/45">Status</div>
                      <div className="truncate font-medium">
                        {resultTask?.status || execution.status}
                      </div>
                    </div>
                    <div className="min-w-0">
                      <div className="text-xs text-base-content/45">Duration</div>
                      <div className="truncate font-medium">
                        {resultTask?.elapsed_time || execution.elapsed_time || "-"}
                      </div>
                    </div>
                  </div>

                  {isExecutionInProgress(execution.status) && (
                    <ExecutionTaskProgress
                      status={resultTask?.status ?? execution.status}
                      note={resultTask?.note}
                    />
                  )}

                  <div className="flex h-56 items-center justify-start gap-3 overflow-x-auto rounded-lg bg-base-200/60 p-3">
                    {figures.length > 0 ? (
                      figures.map((figure, index) => (
                        <TaskFigure
                          key={`${figure}-${index}`}
                          path={figure}
                          jsonFigurePath={jsonFigures[index]}
                          qid={submittedTarget}
                          className="h-full w-auto shrink-0 rounded object-contain"
                        />
                      ))
                    ) : resultTask?.task_id ? (
                      <TaskResultFigure
                        taskId={resultTask.task_id}
                        qid={submittedTarget}
                        className="h-full w-auto shrink-0 rounded object-contain"
                      />
                    ) : (
                      <span className="flex w-full justify-center text-sm text-base-content/40">
                        Waiting for a result figure…
                      </span>
                    )}
                  </div>

                  {resultTask?.input_parameters &&
                    Object.keys(resultTask.input_parameters).length > 0 && (
                      <ParametersTable
                        title="Input Parameters"
                        parameters={resultTask.input_parameters}
                        parameterDefinitions={task.input_parameters}
                      />
                    )}
                  {resultTask?.output_parameters &&
                    Object.keys(resultTask.output_parameters).length > 0 && (
                      <ParametersTable
                        title="Output Parameters"
                        parameters={resultTask.output_parameters}
                      />
                    )}
                  {resultTask?.run_parameters &&
                    Object.keys(resultTask.run_parameters).length > 0 && (
                      <ParametersTable
                        title="Run Parameters"
                        parameters={resultTask.run_parameters}
                      />
                    )}

                  <div className="flex flex-wrap justify-end gap-2">
                    <button
                      className="btn btn-sm btn-ghost"
                      onClick={() => updateSearch(CLEARED_TASK_RUN)}
                    >
                      <RotateCcw data-icon="inline-start" />
                      Adjust and run again
                    </button>
                    <AppLink
                      className="btn btn-sm btn-outline"
                      href={`/execution/${encodeURIComponent(submittedChipId)}/${encodeURIComponent(executionId)}`}
                    >
                      <ExternalLink data-icon="inline-start" />
                      Full execution
                    </AppLink>
                    {resultTask?.task_id && (
                      <AppLink
                        className="btn btn-sm btn-primary"
                        href={`/task-results/${resultTask.task_id}`}
                      >
                        Task result
                      </AppLink>
                    )}
                  </div>
                </div>
              )}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
