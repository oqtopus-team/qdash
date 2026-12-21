import { DateTimePicker } from "@/components/ui/DateTimePicker";
import { NumberField } from "@/components/ui/NumberField";
import type { MetricInfo, MetricParameterInfo } from "@/schemas";

import {
  type ParamInputs,
  paramInputError,
  paramInputValue,
  parameterEntries,
  parameterLabel,
} from "./parameters";
import {
  absoluteFromDays,
  DEFAULT_PERIOD_DAYS,
  isoToLocalInput,
  localInputToIso,
  MAX_PERIOD_DAYS,
  type MetricPeriod,
  periodError,
} from "./periods";
import { formatNumber } from "./format";

// Significant digits rather than fraction digits, so small values keep their precision and
// binary floating-point noise (0.1 + 0.2) is not shown. Whole-number fields use it too: a
// typed 2.5 must stay visible so validation can reject it instead of rounding it away.
const NUMBER_FORMAT: Intl.NumberFormatOptions = {
  maximumSignificantDigits: 15,
  useGrouping: false,
};

/**
 * The number a parameter field shows: the typed or stored input, else the exact default.
 * Reading the default itself, not its rounded label, keeps an untouched field from storing
 * a rounded override.
 */
function paramNumber(
  input: string | boolean | undefined,
  info: MetricParameterInfo,
): number | null {
  if (input === undefined) return typeof info.default === "number" ? info.default : null;
  const raw = String(input).trim();
  const parsed = raw === "" ? Number.NaN : Number(raw);
  return Number.isFinite(parsed) ? parsed : null;
}

interface PeriodFieldsProps {
  id: string;
  value: MetricPeriod;
  onChange: (period: MetricPeriod) => void;
  disabled?: boolean;
  /** The metric returns a time series, whose fixed range is capped at `MAX_PERIOD_DAYS`. */
  series?: boolean;
}

/**
 * Period editor: the last N days, or a fixed start and end in the UI time zone. The kind
 * and its values share one row at the small control size.
 */
export function PeriodFields({
  id,
  value,
  onChange,
  disabled = false,
  series = false,
}: PeriodFieldsProps) {
  const error = periodError(value, { series });
  const isAbsolute = value.kind === "absolute";
  const errorId = `${id}-error`;

  const handleKindChange = (kind: string) => {
    if (kind === "absolute" && !isAbsolute) {
      onChange(
        absoluteFromDays(
          value.kind === "relative" && Number.isFinite(value.days)
            ? value.days
            : DEFAULT_PERIOD_DAYS,
        ),
      );
    } else if (kind === "relative" && isAbsolute) {
      onChange({ kind: "relative", days: DEFAULT_PERIOD_DAYS });
    }
  };

  return (
    <fieldset className="min-w-0" disabled={disabled}>
      <div
        className={`grid grid-cols-1 gap-x-3 ${isAbsolute ? "sm:grid-cols-3" : "sm:grid-cols-2"}`}
      >
        <div className="fieldset min-w-0">
          <label htmlFor={`${id}-kind`} className="fieldset-legend">
            Period
          </label>
          <select
            id={`${id}-kind`}
            className="select select-sm w-full"
            value={value.kind}
            onChange={(event) => handleKindChange(event.target.value)}
          >
            <option value="relative">Last days</option>
            <option value="absolute">Fixed range</option>
          </select>
        </div>
        {value.kind === "absolute" ? (
          <>
            <div className="fieldset min-w-0">
              <label htmlFor={`${id}-start`} className="fieldset-legend">
                Start
              </label>
              <DateTimePicker
                id={`${id}-start`}
                size="sm"
                valueFormat="local"
                value={isoToLocalInput(value.start)}
                onChange={(local) => onChange({ ...value, start: localInputToIso(local) })}
                disabled={disabled}
                error={Boolean(error)}
                ariaInvalid={Boolean(error)}
                ariaDescribedBy={error ? errorId : undefined}
              />
            </div>
            <div className="fieldset min-w-0">
              <label htmlFor={`${id}-end`} className="fieldset-legend">
                End
              </label>
              <DateTimePicker
                id={`${id}-end`}
                size="sm"
                valueFormat="local"
                value={isoToLocalInput(value.end)}
                onChange={(local) => onChange({ ...value, end: localInputToIso(local) })}
                disabled={disabled}
                error={Boolean(error)}
                ariaInvalid={Boolean(error)}
                ariaDescribedBy={error ? errorId : undefined}
              />
            </div>
          </>
        ) : (
          <div className="fieldset min-w-0">
            <label htmlFor={`${id}-days`} className="fieldset-legend">
              Days back from now
            </label>
            <NumberField
              id={`${id}-days`}
              size="sm"
              min={1}
              max={MAX_PERIOD_DAYS}
              step={1}
              largeStep={7}
              allowOutOfRange
              format={NUMBER_FORMAT}
              value={Number.isFinite(value.days) ? value.days : null}
              aria-invalid={Boolean(error)}
              aria-describedby={error ? errorId : undefined}
              onValueChange={(days) => onChange({ kind: "relative", days: days ?? Number.NaN })}
            />
          </div>
        )}
      </div>
      {error && (
        <p id={errorId} className="text-xs text-error">
          {error}
        </p>
      )}
    </fieldset>
  );
}

interface ParameterFieldsProps {
  id: string;
  metric: MetricInfo | undefined;
  inputs: ParamInputs;
  onChange: (inputs: ParamInputs) => void;
  disabled?: boolean;
}

/** One input per `Parameter` of a metric, generated from its kind and constraints. */
export function ParameterFields({
  id,
  metric,
  inputs,
  onChange,
  disabled = false,
}: ParameterFieldsProps) {
  const entries = parameterEntries(metric);
  if (entries.length === 0) return null;
  const set = (name: string, value: string | boolean) => onChange({ ...inputs, [name]: value });
  return (
    <fieldset className="fieldset min-w-0" disabled={disabled}>
      <legend className="fieldset-legend">Parameters</legend>
      <div className="grid grid-cols-1 gap-x-3 gap-y-2 sm:grid-cols-2">
        {entries.map(([name, info]) => {
          const inputId = `${id}-param-${name}`;
          const value = paramInputValue(name, info, inputs);
          const error = paramInputError(info, value);
          const label = parameterLabel(name, info);
          const hint = [
            `Default ${typeof info.default === "number" ? formatNumber(info.default) : String(info.default)}`,
            info.min != null ? `min ${formatNumber(info.min)}` : null,
            info.max != null ? `max ${formatNumber(info.max)}` : null,
          ]
            .filter(Boolean)
            .join(" · ");
          if (info.kind === "boolean") {
            return (
              <label key={name} htmlFor={inputId} className="choice-field gap-2 py-1">
                <input
                  id={inputId}
                  type="checkbox"
                  className="toggle toggle-sm"
                  checked={Boolean(value)}
                  onChange={(event) => set(name, event.target.checked)}
                />
                <span className="text-sm">{label}</span>
              </label>
            );
          }
          return (
            <div key={name} className="flex min-w-0 flex-col gap-1">
              <label htmlFor={inputId} className="label text-xs">
                {label}
              </label>
              {info.kind === "choice" ? (
                <select
                  id={inputId}
                  className="select select-sm w-full"
                  value={String(value)}
                  onChange={(event) => set(name, event.target.value)}
                >
                  {(info.choices ?? []).map((choice) => (
                    <option key={choice} value={choice}>
                      {choice}
                    </option>
                  ))}
                </select>
              ) : (
                <NumberField
                  id={inputId}
                  size="sm"
                  step={info.step ?? (info.kind === "integer" ? 1 : "any")}
                  min={info.min ?? undefined}
                  max={info.max ?? undefined}
                  allowOutOfRange
                  format={NUMBER_FORMAT}
                  value={paramNumber(inputs[name], info)}
                  aria-invalid={Boolean(error)}
                  aria-describedby={`${inputId}-hint`}
                  onValueChange={(next) => set(name, next === null ? "" : String(next))}
                />
              )}
              <p
                id={`${inputId}-hint`}
                className={`text-xs ${error ? "text-error" : "text-base-content/60"}`}
              >
                {error ?? hint}
              </p>
            </div>
          );
        })}
      </div>
      <p className="label whitespace-normal">Only values that differ from the default are kept</p>
    </fieldset>
  );
}
