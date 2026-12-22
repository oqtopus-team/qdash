import { zodResolver } from "@hookform/resolvers/zod";
import { useMemo, useRef, useState } from "react";
import { useForm, type FieldErrors } from "react-hook-form";
import { z } from "zod";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { DatePicker } from "@/components/ui/DatePicker";
import { useToast } from "@/components/ui/Toast";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/Tooltip";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import { dateToDateInput, formatDateTime } from "@/lib/utils/datetime";
import { sortSchedulesByNextRun } from "@/lib/utils/flowSchedules";

import type { ScheduleFlowRequest, FlowScheduleSummary } from "@/schemas";
import { flowSchedulesQueryOptions } from "@/features/workflow/workflowQueries";

import { scheduleFlow, deleteFlowSchedule, updateFlowSchedule } from "@/client/flow/flow";

interface FlowSchedulePanelProps {
  flowName: string;
  /** The flow is archived: no new schedules, and paused ones cannot be resumed. */
  archived?: boolean;
}

const SCHEDULED_TIME_PATTERN = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/;

/** Builds the schedule form schema, rejecting a cron expression that an existing schedule uses. */
function createScheduleFormSchema(existingSchedules: readonly Pick<FlowScheduleSummary, "cron">[]) {
  return z.discriminatedUnion("scheduleType", [
    z.object({
      scheduleType: z.literal("cron"),
      cronExpression: z
        .string()
        .trim()
        .min(1, "Please enter a cron expression")
        .refine(
          (cron) => !existingSchedules.some((schedule) => schedule.cron === cron),
          "This cron schedule already exists",
        ),
      scheduledTime: z.string(),
      isActive: z.boolean(),
    }),
    z.object({
      scheduleType: z.literal("one-time"),
      cronExpression: z.string(),
      scheduledTime: z
        .string()
        .trim()
        .regex(SCHEDULED_TIME_PATTERN, "Please select a scheduled time"),
      isActive: z.boolean(),
    }),
  ]);
}

type ScheduleFormSchema = ReturnType<typeof createScheduleFormSchema>;
type ScheduleFormInput = z.input<ScheduleFormSchema>;
type ScheduleFormData = z.output<ScheduleFormSchema>;

const SCHEDULE_FORM_DEFAULTS: ScheduleFormInput = {
  scheduleType: "cron",
  cronExpression: "",
  scheduledTime: "",
  isActive: true,
};

/**
 * Schedule panel for a single flow: create cron or one-time schedules and list them by next run time.
 */
export function FlowSchedulePanel({ flowName, archived = false }: FlowSchedulePanelProps) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [scheduleToDeleteId, setScheduleToDeleteId] = useState<string | null>(null);
  const dateInputRef = useRef<HTMLButtonElement>(null);

  // Fetch schedules for this flow
  const { data: schedulesData, isLoading } = useQuery({
    ...flowSchedulesQueryOptions(flowName),
    refetchInterval: 10000, // Refresh every 10 seconds
  });

  const schedules = useMemo(
    () =>
      sortSchedulesByNextRun(
        (schedulesData?.data &&
          "schedules" in schedulesData.data &&
          schedulesData.data.schedules) ||
          [],
      ),
    [schedulesData],
  );
  const resolver = useMemo(() => zodResolver(createScheduleFormSchema(schedules)), [schedules]);

  const {
    register,
    handleSubmit,
    setValue,
    reset,
    getValues,
    clearErrors,
    watch,
    formState: { errors, isSubmitting },
  } = useForm<ScheduleFormInput, unknown, ScheduleFormData>({
    resolver,
    defaultValues: SCHEDULE_FORM_DEFAULTS,
  });
  const scheduleType = watch("scheduleType");
  const scheduledTime = watch("scheduledTime");

  // Create schedule mutation
  const createScheduleMutation = useMutation({
    mutationFn: ({ data }: { data: ScheduleFlowRequest }) => scheduleFlow(flowName, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["flow-schedules", flowName] });
      queryClient.invalidateQueries({ queryKey: ["flow-schedules"] });
      toast.success("Schedule created successfully!");
      reset({
        ...SCHEDULE_FORM_DEFAULTS,
        scheduleType: getValues("scheduleType"),
        isActive: getValues("isActive"),
      });
    },
    onError: (error: Error) => {
      toast.error(`Failed to create schedule: ${getApiErrorMessage(error, "Unknown error")}`);
    },
  });

  // Delete schedule mutation
  const deleteScheduleMutation = useMutation({
    mutationFn: ({ scheduleId }: { scheduleId: string }) => deleteFlowSchedule(scheduleId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["flow-schedules", flowName] });
      queryClient.invalidateQueries({ queryKey: ["flow-schedules"] });
      toast.success("Schedule deleted successfully!");
      setScheduleToDeleteId(null);
    },
    onError: (error: Error) => {
      toast.error(`Failed to delete schedule: ${getApiErrorMessage(error, "Unknown error")}`);
    },
  });

  // Update schedule mutation (toggle active)
  const updateScheduleMutation = useMutation({
    mutationFn: ({ scheduleId, data }: { scheduleId: string; data: { active: boolean } }) =>
      updateFlowSchedule(scheduleId, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["flow-schedules", flowName] });
      queryClient.invalidateQueries({ queryKey: ["flow-schedules"] });
      toast.success("Schedule updated successfully!");
    },
    onError: (error: Error) => {
      toast.error(`Failed to update schedule: ${getApiErrorMessage(error, "Unknown error")}`);
    },
  });

  /** Submits a validated cron or one-time schedule to the API. */
  const handleCreateSchedule = (data: ScheduleFormData) => {
    if (data.scheduleType === "cron") {
      createScheduleMutation.mutate({
        data: {
          cron: data.cronExpression,
          active: data.isActive,
          parameters: {},
        },
      });
    } else {
      createScheduleMutation.mutate({
        data: {
          scheduled_time: data.scheduledTime,
          parameters: {},
        },
      });
    }
  };

  /** Moves focus to the date input when the scheduled time fails validation. */
  const handleInvalidSchedule = (fieldErrors: FieldErrors<ScheduleFormInput>) => {
    if (fieldErrors.scheduledTime) {
      dateInputRef.current?.focus();
    }
  };

  /** Switches the form between cron and one-time schedules and clears stale field errors. */
  const selectScheduleType = (type: ScheduleFormInput["scheduleType"]) => {
    setValue("scheduleType", type);
    clearErrors();
  };

  /** Stores the JST scheduled time composed from the date, hour and minute controls. */
  const setScheduledTime = (value: string) => {
    setValue("scheduledTime", value, { shouldValidate: true });
  };

  const handleToggleActive = (schedule: FlowScheduleSummary) => {
    if (schedule.schedule_type === "cron") {
      updateScheduleMutation.mutate({
        scheduleId: schedule.schedule_id,
        data: {
          active: !schedule.active,
        },
      });
    }
  };

  const handleConfirmDeleteSchedule = () => {
    if (!scheduleToDeleteId) return;
    deleteScheduleMutation.mutate({ scheduleId: scheduleToDeleteId });
  };

  return (
    <div className="space-y-4">
      <h3 className="text-sm font-medium">Schedule</h3>

      {archived && (
        <p className="rounded bg-base-200 p-3 text-xs text-base-content/70">
          This workflow is archived. Restore it to add or resume schedules.
        </p>
      )}

      <form
        hidden={archived}
        className="space-y-4"
        onSubmit={handleSubmit(handleCreateSchedule, handleInvalidSchedule)}
        noValidate
      >
        {/* Schedule Type Toggle */}
        <div className="flex gap-2">
          <button
            type="button"
            onClick={() => selectScheduleType("cron")}
            className={`btn btn-xs flex-1 ${scheduleType === "cron" ? "btn-primary" : "btn-ghost"}`}
          >
            Cron
          </button>
          <button
            type="button"
            onClick={() => selectScheduleType("one-time")}
            className={`btn btn-xs flex-1 ${
              scheduleType === "one-time" ? "btn-primary" : "btn-ghost"
            }`}
          >
            One-time
          </button>
        </div>

        {/* Cron Schedule Form */}
        {scheduleType === "cron" && (
          <div className="space-y-3">
            <div className="form-control flex flex-col gap-1">
              <label className="label" htmlFor="schedule-cron-input">
                <span className="label-text text-xs">Cron Expression</span>
              </label>
              <input
                id="schedule-cron-input"
                type="text"
                placeholder="0 2 * * * (daily at 2:00 JST)"
                className={`input input-bordered input-sm font-mono text-xs ${
                  errors.cronExpression ? "input-error" : ""
                }`}
                aria-invalid={Boolean(errors.cronExpression)}
                aria-describedby={errors.cronExpression ? "schedule-cron-error" : undefined}
                {...register("cronExpression")}
              />
              {errors.cronExpression && (
                <p id="schedule-cron-error" role="alert" className="text-xs text-error">
                  {errors.cronExpression.message}
                </p>
              )}
              <label className="label">
                <span className="label-text-alt text-xs">Timezone: Asia/Tokyo (JST)</span>
              </label>
              <label className="label py-0">
                <span className="label-text-alt text-xs">You can add multiple cron schedules</span>
              </label>
            </div>

            <div className="form-control flex flex-col gap-1">
              <label className="choice-field text-xs">
                <input
                  type="checkbox"
                  className="checkbox checkbox-sm checkbox-primary"
                  {...register("isActive")}
                />
                <span>Enable schedule immediately</span>
              </label>
              <label className="label">
                <span className="label-text-alt text-xs">
                  If unchecked, the schedule will be created but paused
                </span>
              </label>
            </div>
          </div>
        )}

        {/* One-time Schedule Form */}
        {scheduleType === "one-time" && (
          <div className="space-y-3">
            <div className="form-control flex flex-col gap-1">
              <label className="label" htmlFor="schedule-date-input">
                <span className="label-text text-xs">Date (JST)</span>
              </label>
              <DatePicker
                id="schedule-date-input"
                buttonRef={dateInputRef}
                size="sm"
                clearable
                className="text-xs"
                error={Boolean(errors.scheduledTime)}
                ariaInvalid={Boolean(errors.scheduledTime)}
                ariaDescribedBy={errors.scheduledTime ? "schedule-time-error" : undefined}
                value={scheduledTime.split("T")[0] || ""}
                onChange={(date) => {
                  const timePart = scheduledTime.split("T")[1] || "00:00";
                  setScheduledTime(`${date}T${timePart}`);
                }}
              />
              {errors.scheduledTime && (
                <p id="schedule-time-error" role="alert" className="text-xs text-error">
                  {errors.scheduledTime.message}
                </p>
              )}
            </div>
            <div className="form-control flex flex-col gap-1">
              <label className="label">
                <span className="label-text text-xs">Time (JST)</span>
              </label>
              <div className="flex gap-2">
                <select
                  aria-label="Hour (JST)"
                  className="select select-bordered select-sm text-xs flex-1"
                  value={scheduledTime.split("T")[1]?.split(":")[0] || "00"}
                  onChange={(e) => {
                    const date = scheduledTime.split("T")[0] || dateToDateInput(new Date());
                    const currentMinute = scheduledTime.split("T")[1]?.split(":")[1] || "00";
                    setScheduledTime(`${date}T${e.target.value}:${currentMinute}`);
                  }}
                >
                  {Array.from({ length: 24 }, (_, i) => {
                    const hour = i.toString().padStart(2, "0");
                    return (
                      <option key={hour} value={hour}>
                        {hour}
                      </option>
                    );
                  })}
                </select>
                <span className="text-sm">:</span>
                <select
                  aria-label="Minute (JST)"
                  className="select select-bordered select-sm text-xs flex-1"
                  value={scheduledTime.split("T")[1]?.split(":")[1] || "00"}
                  onChange={(e) => {
                    const date = scheduledTime.split("T")[0] || dateToDateInput(new Date());
                    const currentHour = scheduledTime.split("T")[1]?.split(":")[0] || "00";
                    setScheduledTime(`${date}T${currentHour}:${e.target.value}`);
                  }}
                >
                  {Array.from({ length: 12 }, (_, i) => {
                    const minute = (i * 5).toString().padStart(2, "0");
                    return (
                      <option key={minute} value={minute}>
                        {minute}
                      </option>
                    );
                  })}
                </select>
              </div>
            </div>
            <label className="label py-0">
              <span className="label-text-alt text-xs">Timezone: Asia/Tokyo (JST)</span>
            </label>
          </div>
        )}

        {/* Create Button */}
        <button
          type="submit"
          className="btn btn-sm btn-primary w-full"
          disabled={createScheduleMutation.isPending || isSubmitting}
        >
          {createScheduleMutation.isPending ? (
            <span className="loading loading-spinner loading-xs"></span>
          ) : scheduleType === "cron" ? (
            "Add Cron Schedule"
          ) : (
            "Create One-time Schedule"
          )}
        </button>
      </form>

      {/* Existing Schedules List */}
      <div className="divider my-2"></div>

      <h4 className="text-xs font-medium text-base-content/60">Active Schedules</h4>

      {isLoading ? (
        <div className="flex justify-center py-4">
          <span className="loading loading-spinner loading-sm"></span>
        </div>
      ) : schedules.length === 0 ? (
        <p className="text-xs text-base-content/50 text-center py-4">No schedules configured</p>
      ) : (
        <div className="space-y-2">
          {schedules.map((schedule) => (
            <div
              key={schedule.schedule_id}
              className={`rounded p-3 space-y-2 ${
                schedule.active ? "bg-base-200" : "bg-base-200/50 opacity-60"
              }`}
            >
              <div className="flex items-start justify-between">
                <div className="flex-1">
                  <div className="flex items-center gap-2">
                    <span
                      className={`badge badge-xs ${
                        schedule.schedule_type === "cron" ? "badge-primary" : "badge-secondary"
                      }`}
                    >
                      {schedule.schedule_type}
                    </span>
                    {!schedule.active && <span className="badge badge-xs badge-ghost">Paused</span>}
                  </div>
                  {schedule.cron && (
                    <p
                      className={`text-xs font-mono mt-1 ${
                        schedule.active ? "text-base-content" : "text-base-content/50"
                      }`}
                    >
                      {schedule.cron}
                    </p>
                  )}
                  {schedule.next_run && schedule.active && (
                    <p className="text-xs text-base-content/50 mt-1">
                      Next: {formatDateTime(schedule.next_run)}
                    </p>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  {schedule.schedule_type === "cron" && (
                    <label className="flex items-center gap-1 cursor-pointer">
                      <input
                        type="checkbox"
                        className="toggle toggle-success toggle-xs"
                        aria-label="Schedule active"
                        checked={schedule.active}
                        onChange={() => handleToggleActive(schedule)}
                        disabled={
                          updateScheduleMutation.isPending || (archived && !schedule.active)
                        }
                        title={
                          archived && !schedule.active
                            ? "Restore the workflow to resume this schedule"
                            : undefined
                        }
                      />
                    </label>
                  )}
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        onClick={() => setScheduleToDeleteId(schedule.schedule_id)}
                        className="btn btn-xs btn-square btn-ghost text-error"
                        disabled={deleteScheduleMutation.isPending}
                        aria-label="Delete schedule"
                      >
                        <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent>Delete schedule</TooltipContent>
                  </Tooltip>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Cron Expression Helper */}
      {scheduleType === "cron" && !archived && (
        <div className="bg-base-200 rounded p-3 mt-4">
          <h5 className="text-xs font-medium text-base-content/60 mb-2">Cron Examples</h5>
          <div className="space-y-1 text-xs text-base-content/50">
            <p>
              <code className="text-base-content">0 2 * * *</code> - Daily at 2:00 AM
            </p>
            <p>
              <code className="text-base-content">0 */6 * * *</code> - Every 6 hours
            </p>
            <p>
              <code className="text-base-content">0 0 * * 1</code> - Every Monday at midnight
            </p>
            <p>
              <code className="text-base-content">30 14 1 * *</code> - 1st of month at 2:30 PM
            </p>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={scheduleToDeleteId !== null}
        title="Delete schedule?"
        description="This schedule will be permanently deleted. This action cannot be undone."
        confirmLabel="Delete schedule"
        onConfirm={handleConfirmDeleteSchedule}
        onOpenChange={(open) => !open && setScheduleToDeleteId(null)}
        pending={deleteScheduleMutation.isPending}
        destructive
      />
    </div>
  );
}
