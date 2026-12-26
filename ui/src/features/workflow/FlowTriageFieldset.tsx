import { useId } from "react";

import { RunTriageMode, type RunTriageConfig } from "@/schemas";

export interface FlowTriageSettings {
  enabled: boolean;
  mode: RunTriageMode;
  maxRetriesPerQubit: number;
}

export const DEFAULT_TRIAGE_SETTINGS: FlowTriageSettings = {
  enabled: false,
  mode: RunTriageMode.triage_only,
  maxRetriesPerQubit: 1,
};

const RETRY_CHOICES = [1, 2, 3] as const;

const MODE_OPTIONS: ReadonlyArray<{ value: RunTriageMode; label: string; help: string }> = [
  {
    value: RunTriageMode.triage_only,
    label: "Triage & Reanalyze (read-only)",
    help: "Evaluates figures and reanalyzes offline. Never measures again.",
  },
  {
    value: RunTriageMode.auto_recover,
    label: "Triage & Auto-Recover",
    help: "May also retry recoverable qubits in a bounded agent session.",
  },
];

/** The request's triage, or undefined when the run should not be triaged. */
export function triageConfigOf(settings: FlowTriageSettings): RunTriageConfig | undefined {
  if (!settings.enabled) return undefined;
  return settings.mode === RunTriageMode.auto_recover
    ? { enabled: true, mode: settings.mode, max_retries_per_qubit: settings.maxRetriesPerQubit }
    : { enabled: true, mode: settings.mode };
}

interface FlowTriageFieldsetProps {
  value: FlowTriageSettings;
  onChange: (next: FlowTriageSettings) => void;
  /** Why triage cannot be enabled for this run; null when it can. */
  unavailableReason: string | null;
}

/** Opt-in post-run Agent triage of a flow run's failed and borderline tasks. */
export function FlowTriageFieldset({
  value,
  onChange,
  unavailableReason,
}: FlowTriageFieldsetProps) {
  const helpId = useId();
  const retriesId = useId();
  // An earlier choice must not look active once the run can no longer be triaged.
  const enabled = value.enabled && unavailableReason === null;
  const update = (patch: Partial<FlowTriageSettings>) => onChange({ ...value, ...patch });

  return (
    <fieldset className="fieldset gap-3 border-t border-base-300 pt-4">
      <legend className="fieldset-legend">Agent Triage</legend>
      <label className="choice-field gap-3">
        <input
          type="checkbox"
          className="toggle toggle-primary toggle-sm"
          checked={enabled}
          disabled={unavailableReason !== null}
          aria-describedby={helpId}
          onChange={(event) => update({ enabled: event.target.checked })}
        />
        <span className="text-sm">Enable post-run Agent Triage</span>
      </label>
      <p id={helpId} className="label whitespace-normal">
        {unavailableReason ??
          "When the run ends, QDash checks its task results and opens an Agent chat only for failed or borderline tasks. A clean run costs no model call."}
      </p>
      {enabled && (
        <div className="space-y-3">
          <div role="radiogroup" aria-label="Triage mode" className="space-y-2">
            {MODE_OPTIONS.map((option) => (
              <label key={option.value} className="choice-field gap-3">
                <input
                  type="radio"
                  name="triage-mode"
                  className="radio radio-sm"
                  value={option.value}
                  checked={value.mode === option.value}
                  onChange={() => update({ mode: option.value })}
                />
                <span>
                  <span className="block text-sm">{option.label}</span>
                  <span className="block text-xs text-base-content/60">{option.help}</span>
                </span>
              </label>
            ))}
          </div>
          {value.mode === RunTriageMode.auto_recover && (
            <label className="block space-y-1" htmlFor={retriesId}>
              <span className="text-sm">Max retries per qubit</span>
              <select
                id={retriesId}
                className="select select-sm w-full sm:w-32"
                value={value.maxRetriesPerQubit}
                onChange={(event) => update({ maxRetriesPerQubit: Number(event.target.value) })}
              >
                {RETRY_CHOICES.map((choice) => (
                  <option key={choice} value={choice}>
                    {choice}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
      )}
    </fieldset>
  );
}
