"""Declarative calibration pipeline specification, version 2.

A pipeline spec is what an agent (or a user) writes to run a calibration
without authoring a Python flow: targets, an ordered list of steps, and the
settings of every task call. Every step maps onto one of the Step classes in
``qdash.workflow.service.steps``; the spec cannot reference anything else, so
the handshake between the API (which validates and dispatches) and the worker
(which builds the Step objects) is this module alone.

Version 2 lists :class:`~qdash.datamodel.task_call.TaskCall` entries instead of
task names, so one step can run the same task several times with different
settings. Each calibration step has a ``step_id`` unique within the pipeline and
each call a ``call_id`` unique within its step; filters reference them to select
exactly one step or call. :func:`migrate_pipeline_spec` converts a version 1 spec.

The package stays free of workflow imports so the API process, which has no
Prefect runtime, can validate a spec. ``STEP_CATALOG`` therefore restates each
Step class's ``requires`` / ``provides``; ``tests/qdash/workflow`` asserts the
two agree.

Submodules: :mod:`.defaults` (default task calls), :mod:`.targets`, :mod:`.steps`
(step models), :mod:`.catalog` (step catalog and step helpers), :mod:`.spec`
(spec model and validation), and :mod:`.migration` (version 1 conversion).
"""

from qdash.datamodel.calibration_pipeline.catalog import (
    BRINGUP_METRICS,
    INITIAL_CONTEXT_KEYS,
    ONE_QUBIT_CHECK_METRICS,
    ONE_QUBIT_FINE_TUNE_METRICS,
    STEP_CATALOG,
    PipelineStepKind,
    StepCatalogEntry,
    TaskScope,
    step_calls,
    step_continue_on_failure,
    step_id,
    step_manual_rounds,
    step_name,
    step_provides,
    step_tasks,
)
from qdash.datamodel.calibration_pipeline.defaults import (
    BRINGUP_TASKS,
    CHECK_1Q_TASKS,
    CONFIGURE_ALL_CALL,
    CONFIGURE_CALL,
    FULL_1Q_TASKS,
    FULL_1Q_TASKS_AFTER_CHECK,
    FULL_2Q_TASKS,
    SPEC_VERSION,
    STEP_ID_PATTERN,
    calls_with_configure,
    configure_all_call,
)
from qdash.datamodel.calibration_pipeline.migration import (
    LegacyExecutionModeError,
    SpecMigration,
    migrate_pipeline_spec,
)
from qdash.datamodel.calibration_pipeline.spec import (
    CalibrationPipelineSpec,
    pipeline_spec_json_schema,
    pipeline_warnings,
    validate_step_chain,
)
from qdash.datamodel.calibration_pipeline.steps import (
    BringUpStep,
    ConfigureAllStep,
    CustomOneQubitStep,
    CustomTwoQubitStep,
    FilterByMetricStep,
    FilterByStatusStep,
    GenerateCRScheduleStep,
    OneQubitCheckStep,
    OneQubitFineTuneStep,
    PipelineStep,
    TwoQubitCalibrationStep,
)
from qdash.datamodel.calibration_pipeline.targets import (
    PipelineTargets,
    QubitIdPair,
)

__all__ = [
    "BRINGUP_METRICS",
    "BRINGUP_TASKS",
    "CHECK_1Q_TASKS",
    "CONFIGURE_ALL_CALL",
    "CONFIGURE_CALL",
    "FULL_1Q_TASKS",
    "FULL_1Q_TASKS_AFTER_CHECK",
    "FULL_2Q_TASKS",
    "INITIAL_CONTEXT_KEYS",
    "ONE_QUBIT_CHECK_METRICS",
    "ONE_QUBIT_FINE_TUNE_METRICS",
    "SPEC_VERSION",
    "STEP_CATALOG",
    "STEP_ID_PATTERN",
    "BringUpStep",
    "CalibrationPipelineSpec",
    "ConfigureAllStep",
    "CustomOneQubitStep",
    "CustomTwoQubitStep",
    "FilterByMetricStep",
    "FilterByStatusStep",
    "GenerateCRScheduleStep",
    "LegacyExecutionModeError",
    "OneQubitCheckStep",
    "OneQubitFineTuneStep",
    "PipelineStep",
    "PipelineStepKind",
    "PipelineTargets",
    "QubitIdPair",
    "SpecMigration",
    "StepCatalogEntry",
    "TaskScope",
    "TwoQubitCalibrationStep",
    "calls_with_configure",
    "configure_all_call",
    "migrate_pipeline_spec",
    "pipeline_spec_json_schema",
    "pipeline_warnings",
    "step_calls",
    "step_continue_on_failure",
    "step_id",
    "step_manual_rounds",
    "step_name",
    "step_provides",
    "step_tasks",
    "validate_step_chain",
]
