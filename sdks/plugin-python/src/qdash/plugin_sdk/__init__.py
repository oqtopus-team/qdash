"""Contracts for building QDash backend and calibration task plugins.

A plugin implements :class:`BaseBackend` and :class:`BaseTask` against these types and
needs only Pydantic at run time. QDash imports the same classes, so a plugin's tasks
register with the QDash worker that loads them.
"""

from qdash.plugin_sdk.backend import (
    BackendSessionConfig,
    BaseBackend,
    CalibrationDataProvider,
    ConfigRepositoryLayout,
)
from qdash.plugin_sdk.figures import (
    ALLOWED_FIGURE_ROLES,
    FIGURE_ROLE_META_KEY,
    figure_role_suffix,
    set_figure_role,
)
from qdash.plugin_sdk.logging import run_logger
from qdash.plugin_sdk.manifest import BackendManifest, ConfigPreset
from qdash.plugin_sdk.parameter_spec import (
    DatabaseResolution,
    InputOverrides,
    ParameterDef,
    ParameterEntry,
    ParameterRef,
    inputs,
    outputs,
)
from qdash.plugin_sdk.parameters import (
    SWEEP_OVERRIDE_VALUE_TYPES,
    SWEEP_VALUE_TYPES,
    InputParameterModel,
    InputParameterSpec,
    OutputParameterModel,
    OutputParameterSpec,
    ParameterModel,
    ParameterSpec,
    RunParameterModel,
    RunParameterSpec,
    TaskDocumentation,
    TaskType,
    TaskTypes,
    TaskWarning,
    compatible_value_type,
    is_sweep_value_type,
)
from qdash.plugin_sdk.progress import ProgressPlan, ProgressReporter, TaskProgress
from qdash.plugin_sdk.quality_warnings import (
    FREQUENCY_EDGE_MARGIN_GHZ,
    FREQUENCY_NEAR_WINDOW_EDGE,
    frequency_edge_warning,
)
from qdash.plugin_sdk.results import PostProcessResult, PreProcessResult, RunResult
from qdash.plugin_sdk.scheduler import (
    OneQubitScheduleInput,
    OneQubitSchedulerPlugin,
    ResourceConflictOneQubitScheduler,
    ResourceConflictTwoQubitScheduler,
    SchedulePlan,
    TwoQubitScheduleInput,
    TwoQubitSchedulerPlugin,
)
from qdash.plugin_sdk.task import BaseTask, batch_run_stub
from qdash.plugin_sdk.units import (
    FREQUENCY_UNITS,
    TIME_UNITS,
    Unit,
    UnitFamily,
    convert_unit,
    is_frequency_unit,
    is_time_unit,
    parse_unit,
    unit_family,
)
from qdash.plugin_sdk.wiring import WiringIR

__all__ = [
    "ALLOWED_FIGURE_ROLES",
    "FIGURE_ROLE_META_KEY",
    "FREQUENCY_EDGE_MARGIN_GHZ",
    "FREQUENCY_NEAR_WINDOW_EDGE",
    "FREQUENCY_UNITS",
    "SWEEP_OVERRIDE_VALUE_TYPES",
    "SWEEP_VALUE_TYPES",
    "TIME_UNITS",
    "BackendManifest",
    "BackendSessionConfig",
    "BaseBackend",
    "BaseTask",
    "CalibrationDataProvider",
    "ConfigPreset",
    "ConfigRepositoryLayout",
    "DatabaseResolution",
    "InputOverrides",
    "InputParameterModel",
    "InputParameterSpec",
    "OneQubitScheduleInput",
    "OneQubitSchedulerPlugin",
    "OutputParameterModel",
    "OutputParameterSpec",
    "ParameterDef",
    "ParameterEntry",
    "ParameterModel",
    "ParameterRef",
    "ParameterSpec",
    "PostProcessResult",
    "PreProcessResult",
    "ProgressPlan",
    "ProgressReporter",
    "ResourceConflictOneQubitScheduler",
    "ResourceConflictTwoQubitScheduler",
    "RunParameterModel",
    "RunParameterSpec",
    "RunResult",
    "SchedulePlan",
    "TaskDocumentation",
    "TaskProgress",
    "TaskType",
    "TaskTypes",
    "TaskWarning",
    "TwoQubitScheduleInput",
    "TwoQubitSchedulerPlugin",
    "Unit",
    "UnitFamily",
    "WiringIR",
    "batch_run_stub",
    "compatible_value_type",
    "convert_unit",
    "figure_role_suffix",
    "frequency_edge_warning",
    "inputs",
    "is_frequency_unit",
    "is_sweep_value_type",
    "is_time_unit",
    "outputs",
    "parse_unit",
    "run_logger",
    "set_figure_role",
    "unit_family",
]
