// Shared types for analysis components across qubit detail and analysis pages

export interface TimeSeriesDataPoint {
  time: string;
  value: number | string;
  error?: number;
  unit: string;
  qid?: string;
}

export interface CorrelationDataPoint {
  time: string;
  x: number;
  y: number;
  xUnit: string;
  yUnit: string;
  xDescription?: string;
  yDescription?: string;
  qid?: string;
}

export interface TimeRangeState {
  startAt: string;
  endAt: string;
  isStartAtLocked: boolean;
  isEndAtLocked: boolean;
}

/**
 * Parameter names the time-series API is queried with. The listed names are the common ones;
 * any other metric name from the metrics config is accepted as well.
 */
export type ParameterKey =
  | "t1"
  | "t2_echo"
  | "t2_star"
  | "frequency"
  | "qubit_anharmonicity"
  | "amplitude"
  | "phase"
  | "fidelity"
  | "readout_fidelity"
  | "gate_fidelity"
  | "gate_duration"
  | "drag_coefficient"
  | "pi_pulse_amplitude"
  | "pi_pulse_duration"
  | (string & {});

export type TagKey = "latest" | "daily" | "weekly" | "monthly" | (string & {});

export interface CSVExportOptions {
  filename: string;
  headers: string[];
  data: (string | number)[][];
}
