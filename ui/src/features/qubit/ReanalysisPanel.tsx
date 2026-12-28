import React, { useId, useMemo, type Ref } from "react";

import { zodResolver } from "@hookform/resolvers/zod";
import { RotateCcw, Sparkles } from "lucide-react";
import { lazyComponent } from "@/lib/lazyComponent";
import { useController, useForm, type UseFormRegisterReturn } from "react-hook-form";
import { z } from "zod";

import type {
  ReanalyzeQubitSpectroscopyParams,
  ReanalyzeResonatorSpectroscopyParams,
} from "@/schemas";

import {
  useReanalyzeQubitSpectroscopy,
  useReanalyzeResonatorSpectroscopy,
} from "@/client/chip/chip";
import { NumberField } from "@/components/ui/NumberField";
import { Select } from "@/components/ui/Select";
import type { SelectOption } from "@/components/ui/selectOptions";

// Plotly references `window` at import time, so we can't SSR it. Load lazily on the client.
const Plot = lazyComponent(() => import("@/components/charts/Plot"));

type ReanalyzeKind = "resonator" | "qubit";

interface ReanalysisPanelProps {
  chipId: string;
  qubitId: string;
  /** Workflow task name, used to pick which analysis pipeline to call. */
  taskName: string;
  /** Specific task result to re-analyze. Falls back to "latest" on the server when null. */
  sourceTaskId?: string | null;
}

const RESONATOR_TASK = "CheckResonatorSpectroscopy";
const QUBIT_TASK = "CheckQubitSpectroscopy";

/** Renders the reanalysis form matching the task, or nothing for unsupported tasks. */
export function ReanalysisPanel({ chipId, qubitId, taskName, sourceTaskId }: ReanalysisPanelProps) {
  const kind: ReanalyzeKind | null =
    taskName === RESONATOR_TASK ? "resonator" : taskName === QUBIT_TASK ? "qubit" : null;

  if (!kind) return null;

  return kind === "resonator" ? (
    <ResonatorReanalysis chipId={chipId} qubitId={qubitId} sourceTaskId={sourceTaskId} />
  ) : (
    <QubitReanalysis chipId={chipId} qubitId={qubitId} sourceTaskId={sourceTaskId} />
  );
}

// ── Schema helpers ────────────────────────────────────────────────────────

const NUMBER_ERROR = "Must be a number";
const POSITIVE_INTEGER_ERROR = "Must be a positive integer";
const FREQUENCY_WINDOW_ERROR = "Must be greater than frequency_min";

/** An optional finite override; null keeps the original task's value. */
const optionalNumber = z.number({ error: NUMBER_ERROR }).nullable();

/** Form fields of the optional frequency window (GHz) shared by both reanalyses. */
const frequencyWindowShape = {
  frequency_min: optionalNumber,
  frequency_max: optionalNumber,
};

/** Adds a field issue on frequency_max when both window edges are set and the window is empty. */
function checkFrequencyWindow(
  ctx: z.RefinementCtx,
  values: { frequency_min: number | null; frequency_max: number | null },
) {
  const { frequency_min: min, frequency_max: max } = values;
  if (min !== null && max !== null && min >= max) {
    ctx.addIssue({ code: "custom", path: ["frequency_max"], message: FREQUENCY_WINDOW_ERROR });
  }
}

const DEFAULT_FREQUENCY_WINDOW = { frequency_min: null, frequency_max: null };

// ── Resonator-spectroscopy panel ──────────────────────────────────────────

const resonatorFormSchema = z
  .object({
    ...frequencyWindowShape,
    num_resonators: optionalNumber,
    high_power_min: optionalNumber,
    high_power_max: optionalNumber,
    low_power: optionalNumber,
    bare_shift_estimator_type: z.enum(["", "config", "high_frequency_strength"]),
    bare_shift_strength_limit: optionalNumber,
  })
  .superRefine((values, ctx) => {
    checkFrequencyWindow(ctx, values);
    const numResonators = values.num_resonators;
    if (numResonators !== null && !(Number.isInteger(numResonators) && numResonators >= 1)) {
      ctx.addIssue({
        code: "custom",
        path: ["num_resonators"],
        message: POSITIVE_INTEGER_ERROR,
      });
    }
  })
  .transform((values): ReanalyzeResonatorSpectroscopyParams => {
    const usingAutoBoundary = values.bare_shift_estimator_type === "high_frequency_strength";
    return {
      frequency_min: values.frequency_min,
      frequency_max: values.frequency_max,
      num_resonators: values.num_resonators,
      high_power_min: usingAutoBoundary ? null : values.high_power_min,
      high_power_max: usingAutoBoundary ? null : values.high_power_max,
      low_power: usingAutoBoundary ? null : values.low_power,
      bare_shift_estimator_type: values.bare_shift_estimator_type || null,
      bare_shift_strength_limit: usingAutoBoundary ? values.bare_shift_strength_limit : null,
    };
  });

type ResonatorFormInput = z.input<typeof resonatorFormSchema>;
type ResonatorFormOutput = z.output<typeof resonatorFormSchema>;

const DEFAULT_RESONATOR_FORM: ResonatorFormInput = {
  ...DEFAULT_FREQUENCY_WINDOW,
  num_resonators: null,
  high_power_min: null,
  high_power_max: null,
  low_power: null,
  bare_shift_estimator_type: "",
  bare_shift_strength_limit: null,
};

const BARE_SHIFT_ESTIMATOR_OPTIONS: SelectOption[] = [
  { value: "", label: "(use original task setting)" },
  { value: "config", label: "manual — specify high/low power explicitly" },
  { value: "high_frequency_strength", label: "auto — detect from FFT energy" },
];

/** Form that previews a resonator-spectroscopy reanalysis with parameter overrides. */
function ResonatorReanalysis({
  chipId,
  qubitId,
  sourceTaskId,
}: Omit<ReanalysisPanelProps, "taskName">) {
  const id = useId();
  const {
    control,
    handleSubmit,
    reset,
    formState: { errors },
  } = useForm<ResonatorFormInput, unknown, ResonatorFormOutput>({
    resolver: zodResolver(resonatorFormSchema),
    defaultValues: DEFAULT_RESONATOR_FORM,
  });
  const { field: frequencyMin } = useController({ control, name: "frequency_min" });
  const { field: frequencyMax } = useController({ control, name: "frequency_max" });
  const { field: numResonators } = useController({ control, name: "num_resonators" });
  const { field: estimatorType } = useController({ control, name: "bare_shift_estimator_type" });
  const { field: highPowerMin } = useController({ control, name: "high_power_min" });
  const { field: highPowerMax } = useController({ control, name: "high_power_max" });
  const { field: lowPower } = useController({ control, name: "low_power" });
  const { field: strengthLimit } = useController({ control, name: "bare_shift_strength_limit" });
  const mutation = useReanalyzeResonatorSpectroscopy();

  const usingAutoBoundary = estimatorType.value === "high_frequency_strength";

  /** Sends the validated parameters to the reanalysis mutation. */
  const onValid = (parameters: ResonatorFormOutput) => {
    mutation.mutate({
      chipId,
      qid: qubitId,
      data: {
        source_task_id: sourceTaskId ?? null,
        parameters,
      },
    });
  };

  /** Restores the default values and clears the mutation state. */
  const handleReset = () => {
    reset(DEFAULT_RESONATOR_FORM);
    mutation.reset();
  };

  return (
    <PanelShell
      title="Re-analyze Resonator Spectroscopy"
      onReset={handleReset}
      onSubmit={handleSubmit(onValid)}
      mutation={mutation}
    >
      <FrequencyWindowFields
        id={id}
        minError={errors.frequency_min?.message}
        maxError={errors.frequency_max?.message}
        minField={frequencyMin}
        maxField={frequencyMax}
      />
      <NumberInputField
        id={`${id}-num_resonators`}
        label="num_resonators"
        placeholder="4"
        positiveInteger
        error={errors.num_resonators?.message}
        field={numResonators}
      />
      <SelectField
        id={`${id}-bare_shift_estimator_type`}
        label="bare_shift_estimator_type"
        options={BARE_SHIFT_ESTIMATOR_OPTIONS}
        value={estimatorType.value}
        onValueChange={estimatorType.onChange}
      />
      <NumberInputField
        id={`${id}-high_power_min`}
        label="high_power_min (dB)"
        placeholder="-20"
        disabled={usingAutoBoundary}
        error={errors.high_power_min?.message}
        field={highPowerMin}
      />
      <NumberInputField
        id={`${id}-high_power_max`}
        label="high_power_max (dB)"
        placeholder="0"
        disabled={usingAutoBoundary}
        error={errors.high_power_max?.message}
        field={highPowerMax}
      />
      <NumberInputField
        id={`${id}-low_power`}
        label="low_power (dB)"
        placeholder="-30"
        disabled={usingAutoBoundary}
        error={errors.low_power?.message}
        field={lowPower}
      />
      <NumberInputField
        id={`${id}-bare_shift_strength_limit`}
        label="bare_shift_strength_limit"
        placeholder="4.0"
        disabled={!usingAutoBoundary}
        error={errors.bare_shift_strength_limit?.message}
        field={strengthLimit}
      />
    </PanelShell>
  );
}

// ── Qubit-spectroscopy panel ──────────────────────────────────────────────

const qubitFormSchema = z
  .object({
    ...frequencyWindowShape,
    binarize_threshold_sigma_plus: optionalNumber,
    binarize_threshold_sigma_minus: optionalNumber,
    top_power: optionalNumber,
    f01_height_min: optionalNumber,
    f12_distance_min: optionalNumber,
    f12_distance_max: optionalNumber,
    f12_height_min: optionalNumber,
    retry_with_trim: z.boolean(),
  })
  .superRefine((values, ctx) => checkFrequencyWindow(ctx, values))
  .transform((values): ReanalyzeQubitSpectroscopyParams => ({
    ...values,
    retry_with_trim: values.retry_with_trim || null,
  }));

type QubitFormInput = z.input<typeof qubitFormSchema>;
type QubitFormOutput = z.output<typeof qubitFormSchema>;

const DEFAULT_QUBIT_FORM: QubitFormInput = {
  ...DEFAULT_FREQUENCY_WINDOW,
  binarize_threshold_sigma_plus: null,
  binarize_threshold_sigma_minus: null,
  top_power: null,
  f01_height_min: null,
  f12_distance_min: null,
  f12_distance_max: null,
  f12_height_min: null,
  retry_with_trim: false,
};

/** Form that previews a qubit-spectroscopy reanalysis with parameter overrides. */
function QubitReanalysis({
  chipId,
  qubitId,
  sourceTaskId,
}: Omit<ReanalysisPanelProps, "taskName">) {
  const id = useId();
  const {
    control,
    register,
    handleSubmit,
    reset,
    formState: { errors },
  } = useForm<QubitFormInput, unknown, QubitFormOutput>({
    resolver: zodResolver(qubitFormSchema),
    defaultValues: DEFAULT_QUBIT_FORM,
  });
  const { field: frequencyMin } = useController({ control, name: "frequency_min" });
  const { field: frequencyMax } = useController({ control, name: "frequency_max" });
  const { field: sigmaPlus } = useController({ control, name: "binarize_threshold_sigma_plus" });
  const { field: sigmaMinus } = useController({ control, name: "binarize_threshold_sigma_minus" });
  const { field: topPower } = useController({ control, name: "top_power" });
  const { field: f01HeightMin } = useController({ control, name: "f01_height_min" });
  const { field: f12DistanceMin } = useController({ control, name: "f12_distance_min" });
  const { field: f12DistanceMax } = useController({ control, name: "f12_distance_max" });
  const { field: f12HeightMin } = useController({ control, name: "f12_height_min" });
  const mutation = useReanalyzeQubitSpectroscopy();

  /** Sends the validated parameters to the reanalysis mutation. */
  const onValid = (parameters: QubitFormOutput) => {
    mutation.mutate({
      chipId,
      qid: qubitId,
      data: {
        source_task_id: sourceTaskId ?? null,
        parameters,
      },
    });
  };

  /** Restores the default values and clears the mutation state. */
  const handleReset = () => {
    reset(DEFAULT_QUBIT_FORM);
    mutation.reset();
  };

  return (
    <PanelShell
      title="Re-analyze Qubit Spectroscopy"
      onReset={handleReset}
      onSubmit={handleSubmit(onValid)}
      mutation={mutation}
    >
      <FrequencyWindowFields
        id={id}
        minError={errors.frequency_min?.message}
        maxError={errors.frequency_max?.message}
        minField={frequencyMin}
        maxField={frequencyMax}
      />
      <NumberInputField
        id={`${id}-binarize_threshold_sigma_plus`}
        label="binarize_threshold_sigma_plus"
        placeholder="3.0"
        error={errors.binarize_threshold_sigma_plus?.message}
        field={sigmaPlus}
      />
      <NumberInputField
        id={`${id}-binarize_threshold_sigma_minus`}
        label="binarize_threshold_sigma_minus"
        placeholder="-2.0"
        error={errors.binarize_threshold_sigma_minus?.message}
        field={sigmaMinus}
      />
      <NumberInputField
        id={`${id}-top_power`}
        label="top_power (dB)"
        placeholder="0"
        error={errors.top_power?.message}
        field={topPower}
      />
      <NumberInputField
        id={`${id}-f01_height_min`}
        label="f01_height_min (dB)"
        placeholder="14.9"
        error={errors.f01_height_min?.message}
        field={f01HeightMin}
      />
      <NumberInputField
        id={`${id}-f12_distance_min`}
        label="f12_distance_min (GHz)"
        placeholder="0.125"
        error={errors.f12_distance_min?.message}
        field={f12DistanceMin}
      />
      <NumberInputField
        id={`${id}-f12_distance_max`}
        label="f12_distance_max (GHz)"
        placeholder="0.5"
        error={errors.f12_distance_max?.message}
        field={f12DistanceMax}
      />
      <NumberInputField
        id={`${id}-f12_height_min`}
        label="f12_height_min (dB)"
        placeholder="14.9"
        error={errors.f12_height_min?.message}
        field={f12HeightMin}
      />
      <CheckboxField
        id={`${id}-retry_with_trim`}
        label="retry_with_trim"
        registration={register("retry_with_trim")}
      />
    </PanelShell>
  );
}

// ── Shared panel chrome ───────────────────────────────────────────────────

interface ReanalyzeMutationLike {
  isPending: boolean;
  isError: boolean;
  error: unknown;
  data?:
    | {
        data?: {
          figure: unknown;
          output_parameters: { name: string; value: number; unit?: string }[];
          source_task_id?: string | null;
        };
      }
    | undefined;
}

interface PanelShellProps {
  title: string;
  children: React.ReactNode;
  mutation: ReanalyzeMutationLike;
  onSubmit: React.FormEventHandler<HTMLFormElement>;
  onReset: () => void;
}

/** Card chrome shared by the reanalysis forms: header, form, mutation error and result. */
function PanelShell({ title, children, mutation, onSubmit, onReset }: PanelShellProps) {
  return (
    <div className="card bg-base-100 border border-base-300">
      <div className="card-body p-4">
        <div className="flex items-center justify-between mb-2">
          <h4 className="font-medium flex items-center gap-2">
            <Sparkles size={16} className="text-primary" />
            {title}
          </h4>
          <span className="badge badge-ghost badge-sm">Preview only</span>
        </div>
        <p className="text-xs text-base-content/60 mb-3">
          Re-runs the analysis on the stored spectroscopy figure with the given overrides. Empty
          fields fall back to the original task&apos;s parameters. A frequency window analyzes and
          shows only that part of the sweep, for example to exclude a spur. The DB is not modified.
        </p>

        <form
          onSubmit={onSubmit}
          // Base UI mirrors each number into a hidden native input with `min` and `step`, whose
          // native validation would block the submit silently before the schema shows its message.
          noValidate
          className="space-y-3"
        >
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">{children}</div>
          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              onClick={onReset}
              disabled={mutation.isPending}
            >
              <RotateCcw data-icon="inline-start" />
              Reset
            </button>
            <button type="submit" className="btn btn-sm btn-primary" disabled={mutation.isPending}>
              {mutation.isPending ? (
                <span className="loading loading-spinner loading-xs" />
              ) : (
                "Preview"
              )}
            </button>
          </div>
        </form>

        {mutation.isError && (
          <div className="alert alert-error mt-3 text-sm">
            <span>Reanalysis failed: {(mutation.error as Error)?.message ?? "unknown"}</span>
          </div>
        )}

        {mutation.data?.data && <ReanalysisResult result={mutation.data.data} />}
      </div>
    </div>
  );
}

// ── Result rendering ──────────────────────────────────────────────────────

interface ReanalysisResultProps {
  result: NonNullable<NonNullable<ReanalyzeMutationLike["data"]>["data"]>;
}

/** Renders the figure and re-estimated outputs returned by a reanalysis. */
function ReanalysisResult({ result }: ReanalysisResultProps) {
  const figure = result.figure as {
    data?: unknown;
    layout?: { autosize?: boolean; [k: string]: unknown };
  } | null;

  const layout = useMemo(
    () => ({
      ...(figure?.layout ?? {}),
      autosize: false,
    }),
    [figure],
  );

  return (
    <div className="mt-4 space-y-3">
      <div>
        <div className="text-xs text-base-content/60 mb-1">
          source_task_id:{" "}
          <span className="font-mono">
            {result.source_task_id ? result.source_task_id.slice(-12) : "inline figure"}
          </span>
        </div>
      </div>

      {figure?.data ? (
        <div className="bg-base-200 rounded-lg p-2 flex justify-center overflow-x-auto">
          <Plot
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            data={figure.data as any}
            layout={layout}
            config={{ displayModeBar: true, responsive: false }}
            useResizeHandler={false}
            style={{ width: "auto", height: "auto" }}
          />
        </div>
      ) : (
        <div className="text-sm text-base-content/60">No figure returned from the server.</div>
      )}

      <div>
        <div className="text-xs font-medium mb-1">Re-estimated outputs</div>
        {result.output_parameters.length === 0 ? (
          <div className="text-xs text-base-content/60">No outputs (e.g. no f01 detected).</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="table table-zebra table-xs">
              <thead>
                <tr>
                  <th>Parameter</th>
                  <th>Value</th>
                  <th>Unit</th>
                </tr>
              </thead>
              <tbody>
                {result.output_parameters.map((p) => (
                  <tr key={p.name}>
                    <td className="font-medium">{p.name}</td>
                    <td className="font-mono">
                      {Number.isFinite(p.value) ? p.value.toFixed(6) : "-"}
                    </td>
                    <td>{p.unit || "-"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

// ── Form primitives ───────────────────────────────────────────────────────

// Significant rather than fraction digits, so a typed frequency such as 7.123456 GHz keeps its
// precision, and no grouping, so large values stay copyable.
const NUMBER_FORMAT: Intl.NumberFormatOptions = {
  maximumSignificantDigits: 15,
  useGrouping: false,
};

const FIELD_CLASS = "flex min-w-0 flex-col gap-1";
const LABEL_CLASS = "text-xs font-mono";

interface FieldErrorProps {
  id: string;
  error?: string;
}

/** Renders the inline validation message for a field. */
function FieldError({ id, error }: FieldErrorProps) {
  if (!error) return null;
  return (
    <p id={`${id}-error`} className="text-sm text-error">
      {error}
    </p>
  );
}

/** The parts of a React Hook Form controller that a numeric field reads and writes. */
interface NumberFieldBinding {
  value: number | null;
  onChange: (value: number | null) => void;
  ref: Ref<HTMLInputElement>;
}

interface NumberInputFieldProps {
  id: string;
  label: string;
  placeholder?: string;
  disabled?: boolean;
  error?: string;
  field: NumberFieldBinding;
  /** Step by whole numbers from 1, while typed out-of-range text still reaches validation. */
  positiveInteger?: boolean;
}

/** Labelled numeric input bound to a React Hook Form controller with an inline error. */
function NumberInputField({
  id,
  label,
  placeholder,
  disabled,
  error,
  field,
  positiveInteger = false,
}: NumberInputFieldProps) {
  return (
    <div className={FIELD_CLASS}>
      <label htmlFor={id} className={LABEL_CLASS}>
        {label}
      </label>
      <NumberField
        id={id}
        size="sm"
        steppers={false}
        format={NUMBER_FORMAT}
        {...(positiveInteger ? { min: 1, step: 1, allowOutOfRange: true } : { step: "any" })}
        placeholder={placeholder}
        disabled={disabled}
        value={field.value}
        onValueChange={field.onChange}
        inputRef={field.ref}
        aria-invalid={Boolean(error)}
        aria-describedby={error ? `${id}-error` : undefined}
      />
      <FieldError id={id} error={error} />
    </div>
  );
}

interface FrequencyWindowFieldsProps {
  id: string;
  minError?: string;
  maxError?: string;
  minField: NumberFieldBinding;
  maxField: NumberFieldBinding;
}

/** The frequency_min and frequency_max inputs (GHz); empty edges keep the full sweep. */
function FrequencyWindowFields({
  id,
  minError,
  maxError,
  minField,
  maxField,
}: FrequencyWindowFieldsProps) {
  return (
    <>
      <NumberInputField
        id={`${id}-frequency_min`}
        label="frequency_min (GHz)"
        placeholder="full sweep"
        error={minError}
        field={minField}
      />
      <NumberInputField
        id={`${id}-frequency_max`}
        label="frequency_max (GHz)"
        placeholder="full sweep"
        error={maxError}
        field={maxField}
      />
    </>
  );
}

interface SelectFieldProps {
  id: string;
  label: string;
  options: SelectOption[];
  value: string;
  onValueChange: (value: string) => void;
}

/** Labelled single-choice dropdown; an empty-string option is a regular choice. */
function SelectField({ id, label, options, value, onValueChange }: SelectFieldProps) {
  return (
    <div className={FIELD_CLASS}>
      <label htmlFor={id} className={LABEL_CLASS}>
        {label}
      </label>
      <Select
        id={id}
        className="input-sm text-xs"
        options={options}
        value={value}
        onValueChange={(next) => onValueChange(next ?? "")}
      />
    </div>
  );
}

interface CheckboxFieldProps {
  id: string;
  label: string;
  registration: UseFormRegisterReturn;
}

/** Labelled checkbox wired to React Hook Form. */
function CheckboxField({ id, label, registration }: CheckboxFieldProps) {
  return (
    <label htmlFor={id} className="choice-field gap-3 text-xs">
      <input id={id} type="checkbox" className="checkbox checkbox-sm" {...registration} />
      <span className="font-mono">{label}</span>
    </label>
  );
}
