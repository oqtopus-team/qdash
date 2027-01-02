"""Declarative calibration specification, version 4.

A calibration spec is what an agent (or a user) writes to run a calibration
without authoring a Python flow: targets, an ordered list of steps, and the
settings of every task call. A step is one of the types in ``STEP_CATALOG``; the
spec cannot reference anything else, so the handshake between the API (which
validates and dispatches) and the worker (which plans and runs the spec) is this
module alone.

Steps list :class:`~qdash.datamodel.task_call.TaskCall` entries, so one step can
run the same task several times with different settings. Each calibration step
has a ``step_id`` unique within the spec and each call a ``call_id`` unique
within its step; filters reference them to select exactly one step or call.
There is one one-qubit step type, ``OneQubit``, and one two-qubit step type,
``TwoQubit``, each running exactly the calls it lists. The order of the steps makes only the
ops that share data wait: filters decide each qubit on its own, and a ``Barrier`` step waits
for everything before it. Older specs are rejected
with a description of the changes (:func:`check_spec_version`); QDash does not
convert them.

The package stays free of workflow imports so the API process, which has no
Prefect runtime, can validate a spec.

Submodules: :mod:`.defaults` (default task calls), :mod:`.targets`, :mod:`.steps`
(step models), :mod:`.catalog` (step catalog and step helpers), :mod:`.chain` (the
step-chain check), :mod:`.spec` (spec model and validation), :mod:`.graph` (the logical workflow graph of a spec), and :mod:`.legacy`
(rejection of older specs).
"""

from qdash.datamodel.calibration_spec.catalog import (
    BRINGUP_METRICS,
    INITIAL_CONTEXT_KEYS,
    STEP_CATALOG,
    CalibrationSpecStepKind,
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
from qdash.datamodel.calibration_spec.chain import (
    FilterReference,
    StepChainCheck,
    StepChainItem,
    StepChainProblem,
    StepChainProblemKind,
    check_step_chain,
)
from qdash.datamodel.calibration_spec.defaults import (
    BRINGUP_TASKS,
    CONFIGURE_ALL_CALL,
    SPEC_VERSION,
    STEP_ID_PATTERN,
    configure_all_call,
)
from qdash.datamodel.calibration_spec.graph import (
    BarrierMode,
    ControlEdge,
    ControlEdgeReason,
    LogicalStepNode,
    LogicalWorkflowGraph,
    StepCondition,
    StepKind,
    build_logical_workflow_graph,
)
from qdash.datamodel.calibration_spec.legacy import (
    FORMER_ONE_QUBIT_METRICS,
    REMOVED_STEP_TYPES,
    SPEC_FIELD_CHANGES,
    SPEC_V3_CHANGES,
    SPEC_V4_CHANGES,
    UnsupportedCalibrationSpecError,
    check_spec_version,
    legacy_spec_problems,
    spec_changes,
)
from qdash.datamodel.calibration_spec.spec import (
    CalibrationSpec,
    calibration_spec_json_schema,
    calibration_spec_warnings,
    step_chain_error,
    step_chain_item,
    validate_step_chain,
)
from qdash.datamodel.calibration_spec.steps import (
    HARDWARE_BATCH_MODES,
    BarrierStep,
    BringUpStep,
    CalibrationSpecStep,
    ConfigureAllStep,
    FilterByMetricStep,
    FilterByStatusStep,
    GenerateCRScheduleStep,
    OneQubitStep,
    TwoQubitStep,
)
from qdash.datamodel.calibration_spec.targets import (
    CalibrationSpecTargets,
    QubitIdPair,
)

__all__ = [
    "BRINGUP_METRICS",
    "BRINGUP_TASKS",
    "CONFIGURE_ALL_CALL",
    "FORMER_ONE_QUBIT_METRICS",
    "HARDWARE_BATCH_MODES",
    "INITIAL_CONTEXT_KEYS",
    "REMOVED_STEP_TYPES",
    "SPEC_FIELD_CHANGES",
    "SPEC_V3_CHANGES",
    "SPEC_V4_CHANGES",
    "SPEC_VERSION",
    "STEP_CATALOG",
    "STEP_ID_PATTERN",
    "BarrierMode",
    "BarrierStep",
    "BringUpStep",
    "CalibrationSpec",
    "CalibrationSpecStep",
    "CalibrationSpecStepKind",
    "CalibrationSpecTargets",
    "ConfigureAllStep",
    "ControlEdge",
    "ControlEdgeReason",
    "FilterByMetricStep",
    "FilterByStatusStep",
    "FilterReference",
    "GenerateCRScheduleStep",
    "LogicalStepNode",
    "LogicalWorkflowGraph",
    "OneQubitStep",
    "QubitIdPair",
    "StepCatalogEntry",
    "StepChainCheck",
    "StepChainItem",
    "StepChainProblem",
    "StepChainProblemKind",
    "StepCondition",
    "StepKind",
    "TaskScope",
    "TwoQubitStep",
    "UnsupportedCalibrationSpecError",
    "build_logical_workflow_graph",
    "calibration_spec_json_schema",
    "calibration_spec_warnings",
    "check_spec_version",
    "check_step_chain",
    "configure_all_call",
    "legacy_spec_problems",
    "spec_changes",
    "step_calls",
    "step_chain_error",
    "step_chain_item",
    "step_continue_on_failure",
    "step_id",
    "step_manual_rounds",
    "step_name",
    "step_provides",
    "step_tasks",
    "validate_step_chain",
]
