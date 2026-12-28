/**
 * Declared output shapes of the chip, qubit, execution, and task-result reads:
 * the `details.data` of `qdash_list_chips`, `qdash_list_chip_qubits`,
 * `qdash_list_executions`, `qdash_get_execution`, and `qdash_get_task_result`.
 *
 * A code mode script's tool declaration shows these fields instead of
 * `unknown`. pi-qdash does not check a response against them, unlike the
 * contracts in `query-contracts.ts`, but the Agent Runtime checks every nested
 * call's data against its tool's output schema, so a field is required only
 * where the API model always serializes it. They follow the API models
 * (`ListChipsResponse`, `ListQubitsResponse`, `ListExecutionsResponse`,
 * `ExecutionResponseDetail`, `TaskResultResponse` under
 * `src/qdash/api/schemas/`), list the fields an analysis reads, and allow the
 * others, such as pi-qdash's `_links`.
 */
import { Type, type TSchema } from "typebox";

import type { QDashQueryParams } from "./qdash-query.js";

const nullable = (schema: TSchema, description?: string) =>
  Type.Union([schema, Type.Null()], description ? { description } : {});

const optionalNullable = (schema: TSchema, description?: string) => Type.Optional(nullable(schema, description));

/** A map with arbitrary keys; `additionalProperties` renders as `[key: string]: T` in tool declarations. */
const keyed = (value: TSchema, description?: string) =>
  Type.Object({}, { additionalProperties: value, ...(description ? { description } : {}) });

const TIMESTAMP = Type.String({ description: "ISO 8601 timestamp." });

const CHIP = Type.Object({
  chip_id: Type.String(),
  size: Type.Optional(Type.Integer()),
  topology_id: optionalNullable(Type.String()),
  qubit_count: Type.Optional(Type.Integer()),
  coupling_count: Type.Optional(Type.Integer()),
  installed_at: optionalNullable(TIMESTAMP),
  activity_status: Type.Optional(Type.String({ description: '"active" or "inactive".' })),
  current_cooldown_id: optionalNullable(Type.String()),
});

export const CHIP_LIST_SCHEMA = Type.Object({
  chips: Type.Array(CHIP),
  total: Type.Integer(),
});

const QUBIT = Type.Object({
  qid: Type.String({ description: 'Stored qubit ID, such as "6".' }),
  chip_id: Type.String(),
  status: Type.Optional(Type.String()),
  data: Type.Optional(
    keyed(
      Type.Unknown(),
      "Stored calibration parameters by name, each usually { value, unit, error, calibrated_at, execution_id, task_id }.",
    ),
  ),
});

export const CHIP_QUBIT_PAGE_SCHEMA = Type.Object({
  qubits: Type.Array(QUBIT),
  total: Type.Integer({ description: "Qubits on the chip across all pages." }),
  limit: Type.Integer(),
  offset: Type.Integer(),
});

const EXECUTION_COMMON = {
  name: Type.String(),
  status: Type.String(),
  message: Type.Optional(Type.String()),
  username: Type.Optional(Type.String()),
  start_at: optionalNullable(TIMESTAMP),
  end_at: optionalNullable(TIMESTAMP),
  elapsed_time: optionalNullable(Type.String()),
  note: Type.Optional(keyed(Type.Unknown())),
};

const EXECUTION_SUMMARY = Type.Object({
  ...EXECUTION_COMMON,
  execution_id: Type.String(),
  tags: Type.Array(Type.String()),
});

export const EXECUTION_PAGE_SCHEMA = Type.Object({
  executions: Type.Array(EXECUTION_SUMMARY, { description: "One page, newest first." }),
  total: optionalNullable(Type.Integer(), "Executions matching the filters across all pages."),
  skip: optionalNullable(Type.Integer()),
  limit: optionalNullable(Type.Integer()),
});

const PARAMETERS = keyed(
  Type.Unknown(),
  "Parameters by name, each usually { value, unit, error, calibrated_at, ... }; null for a missing one.",
);

const EXECUTION_TASK = Type.Object({
  task_id: optionalNullable(Type.String()),
  name: Type.Optional(Type.String({ description: "Task name, such as CheckT1." })),
  qid: optionalNullable(Type.String()),
  status: Type.Optional(Type.String()),
  message: optionalNullable(Type.String()),
  upstream_id: optionalNullable(Type.String()),
  task_type: optionalNullable(Type.String()),
  output_parameters: optionalNullable(PARAMETERS),
  output_parameter_names: optionalNullable(Type.Array(Type.String())),
  start_at: optionalNullable(TIMESTAMP),
  end_at: optionalNullable(TIMESTAMP),
  elapsed_time: optionalNullable(Type.String()),
});

export const EXECUTION_DETAIL_SCHEMA = Type.Object({
  ...EXECUTION_COMMON,
  flow_name: Type.Optional(Type.String()),
  chip_id: Type.Optional(Type.String()),
  tags: Type.Optional(Type.Array(Type.String())),
  task: Type.Array(EXECUTION_TASK, { description: "The execution's task runs, in run order." }),
  run_progress: optionalNullable(
    Type.Object({
      name: Type.String(),
      root_execution_id: Type.String(),
      status: Type.String({ description: "Status of the whole calibration run." }),
      steps: Type.Array(Type.Unknown()),
    }),
  ),
});

export const TASK_RESULT_SCHEMA = Type.Object({
  task_id: Type.String(),
  task_name: Type.String(),
  qid: Type.String({ description: 'Qubit or coupling ID, such as "6" or "6-7".' }),
  chip_id: Type.Optional(Type.String()),
  status: Type.String(),
  execution_id: Type.String(),
  flow_name: Type.Optional(Type.String()),
  username: Type.Optional(Type.String()),
  message: Type.Optional(Type.String()),
  input_parameters: PARAMETERS,
  output_parameters: PARAMETERS,
  output_parameter_names: Type.Optional(Type.Array(Type.String())),
  figure_path: Type.Array(Type.String()),
  json_figure_path: Type.Array(Type.String()),
  tags: Type.Optional(Type.Array(Type.String())),
  source_task_id: optionalNullable(Type.String()),
  start_at: optionalNullable(TIMESTAMP),
  end_at: optionalNullable(TIMESTAMP),
  elapsed_time: optionalNullable(Type.String()),
});

/** Declared, unchecked output schema of each query action that has one. */
export const QUERY_OUTPUT_SCHEMAS: Partial<Record<QDashQueryParams["action"], TSchema>> = {
  chips: CHIP_LIST_SCHEMA,
  chip_qubits: CHIP_QUBIT_PAGE_SCHEMA,
  executions: EXECUTION_PAGE_SCHEMA,
  execution: EXECUTION_DETAIL_SCHEMA,
  task_result: TASK_RESULT_SCHEMA,
};
