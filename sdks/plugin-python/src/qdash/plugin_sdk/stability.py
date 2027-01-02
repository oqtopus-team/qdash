"""How stable each public name of :mod:`qdash.plugin_sdk` is across contract releases.

Every name in ``qdash.plugin_sdk.__all__`` has exactly one :data:`StabilityLevel`:

``stable``
    Covered by :data:`~qdash.plugin_sdk.PLUGIN_SDK_API_VERSION`. Within one major version a
    stable name is never removed or changed incompatibly; ``scripts/check_plugin_sdk_api.py``
    compares every stable name against the committed API baseline.
``experimental``
    A newer extension point whose shape may still change in a minor contract release. A
    plugin may use it but should pin the minor version it was built against.
``deprecated``
    Still works, but is scheduled for removal in the next major contract release.
``internal``
    Not part of the contract: private modules and ``_``-prefixed names, which may change in
    any release.

A type that a stable signature requires or returns is stable too. A stable class may still
offer an optional experimental extension point: ``PluginSpec`` fields such as
``agent_tools``, ``target_planners`` or ``scheduling_policies`` and the ``BaseBackend``
planning hooks default to empty or ``None``, so a plugin that leaves them unset depends only
on the stable contract.

Helpers QDash core and the in-repo backends share but plugin authors rarely need (runtime
service installation, version parsing, unit and qubit-identifier tables, QuEL-1 wiring
helpers) are not exported from ``qdash.plugin_sdk``. They are ``internal``, like every name
imported from a submodule directly: the backends that ship with QDash import them from their
submodule, and an external plugin should not rely on them.

The classification is data, not documentation, so tooling and tests can read it.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "PUBLIC_API_STABILITY",
    "TESTING_API_STABILITY",
    "StabilityLevel",
    "get_api_stability",
    "symbols_by_stability",
]

StabilityLevel = Literal["stable", "experimental", "deprecated", "internal"]
"""The compatibility promise a public SDK name carries; see the module docstring."""

_STABLE: Final = frozenset(
    {
        # Plugin registration.
        "PluginSpec",
        "BackendSpec",
        "TaskSpec",
        "HookSpec",
        "KnowledgeSpec",
        # Backend, manifest, and capability contracts.
        "BackendManifest",
        "BackendCapability",
        "BaseBackend",
        "BackendSessionConfig",
        "CalibrationDataProvider",
        "TaskResultProvider",
        "TaskResultParameters",
        "CalibrationNoteCapability",
        "DeferredCalibrationNoteCapability",
        "ParameterExportCapability",
        "ConfigSyncCapability",
        "SessionModeCapability",
        "SharedResourceCapability",
        "LockScope",
        "BeforeTaskRunHook",
        "WiringCapability",
        "ConfigTreeSpec",
        "ChipSetupSpec",
        "ChipSetupRequest",
        "ChipSetupSource",
        "ChipSetupError",
        "ConfigPreset",
        "SeedImportSpec",
        "SeedParameterFile",
        "ParameterYamlSyncSpec",
        "MuxLayoutSpec",
        "SessionRunPolicySpec",
        "PreflightContext",
        "PreflightProblem",
        "PreflightTaskInfo",
        "PreflightCallInfo",
        "PreflightCalibrationCallInfo",
        "WiringIR",
        "ProgressPlan",
        "TaskProgress",
        "ProgressReporter",
        "ExecutionConfigProtocol",
        "MuxMappingProtocol",
        "TaskDescriptorProtocol",
        "ParamsUpdater",
        "VerifiedParamsUpdater",
        "ParamsApplyRecord",
        "ParamsFieldUndo",
        "ParamsFileUndo",
        "ParamsRollbackResult",
        # Calibration task and parameter contracts.
        "BaseTask",
        "BatchRunner",
        "ParameterSpec",
        "InputParameterSpec",
        "RunParameterSpec",
        "OutputParameterSpec",
        "ParameterModel",
        "InputParameterModel",
        "RunParameterModel",
        "OutputParameterModel",
        "TaskDocumentation",
        "TaskType",
        "TaskTypes",
        "TaskWarning",
        "ParameterDef",
        "ParameterRef",
        "ParameterEntry",
        "DatabaseResolution",
        "InputOverrides",
        "inputs",
        "outputs",
        # Results, figures, units, qubit identifiers, and logging.
        "RunResult",
        "PostProcessResult",
        "r2_quality_metrics",
        "FigureArtifact",
        "FigureLike",
        "ALLOWED_FIGURE_ROLES",
        "PNG_SIGNATURE",
        "set_figure_role",
        "Unit",
        "UnitFamily",
        "UnitLabel",
        "parse_unit",
        "normalize_unit_label",
        "convert_unit",
        "is_frequency_unit",
        "is_time_unit",
        "unit_family",
        "MuxMappingError",
        "resolve_qid",
        "run_logger",
        # Plugin data directory.
        "resolve_plugin_data_dir",
        # Core lifecycle events.
        "PluginEvent",
        "ExecutionStartedEvent",
        "ExecutionCompletedEvent",
        "TaskCompletedEvent",
        "TaskFailedEvent",
        "ParametersUpdatedEvent",
        "EventListener",
        "EventHookHandler",
        "ClosableHook",
        # Contract version handshake.
        "PLUGIN_SDK_API_VERSION",
        "PluginCompatibilityError",
    }
)

_EXPERIMENTAL: Final = frozenset(
    {
        # Interception hooks.
        "BeforeHookSpec",
        "BeforeEvent",
        "BeforeExecutionEvent",
        "BeforeTaskEvent",
        "InterceptDecision",
        "BeforeHookListener",
        "BeforeHookHandler",
        # Agent tools, API routes, exporters, target planners, and scheduling policies.
        "AgentToolSpec",
        "AgentToolContext",
        "AgentToolProtocol",
        "AgentToolFunction",
        "AgentToolHandler",
        "ApiRouteSpec",
        "ExporterSpec",
        "TargetPlannerSpec",
        "SchedulingPolicySpec",
        # Backend and task batch bounds.
        "BatchCapability",
        "BatchMode",
        "BatchSpec",
        # The task catalog.
        "TASK_CATALOG_VERSION",
        "TaskCatalogEntry",
        "build_plugin_task_catalog",
        "task_catalog_entry_from_task",
        # Reanalysis.
        "ReanalysisSpec",
        "TaskReanalyzer",
        "ReanalysisRequest",
        "ReanalysisResult",
        "ReanalysisOutput",
        "ReanalysisInputError",
        "ReanalysisParameterError",
        "ReanalysisQubitError",
        # Typed task parameter access.
        "TaskInputs",
        # Resolving declared inputs from stored calibration records.
        "ResolvedInputs",
        "resolve_database_inputs",
        # Forum and agent events.
        "ForumPostCreatedEvent",
        "ForumReplyCreatedEvent",
        "ForumStatusChangedEvent",
        "AgentInterventionEvent",
        "AgentSessionEvent",
        # Target planning.
        "TargetPlanKind",
        "TopologyView",
        "TargetPlanRequest",
        "ExcludedTarget",
        "TargetPlan",
        "TargetPlanner",
        "IdentityTargetPlanner",
        # Scheduling policies.
        "SchedulingContext",
        "SchedulingOp",
        "SchedulingPolicy",
        "SchedulingProposal",
        # Raw data.
        "ArrayRawData",
        "PreFitRawData",
        "NetCDFDataModel",
        "NetCDFArtifact",
        "NDArray",
        "RawDataArtifact",
        "RawDataFile",
        # Exclusive claims on shared lab resources.
        "ResourceLease",
        "ResourceBusyError",
        # Runtime services.
        "QDashServices",
        "CalibrationNoteStore",
        "ServicesUnavailableError",
        "get_services",
    }
)

_DEPRECATED: Final[frozenset[str]] = frozenset()


def _classify(levels: Mapping[StabilityLevel, frozenset[str]]) -> Mapping[str, StabilityLevel]:
    classified: dict[str, StabilityLevel] = {}
    for level, names in levels.items():
        for name in names:
            if name in classified:
                msg = f"{name!r} is classified as both {classified[name]!r} and {level!r}"
                raise ValueError(msg)
            classified[name] = level
    return MappingProxyType(dict(sorted(classified.items())))


PUBLIC_API_STABILITY: Final[Mapping[str, StabilityLevel]] = _classify(
    {"stable": _STABLE, "experimental": _EXPERIMENTAL, "deprecated": _DEPRECATED}
)
"""The :data:`StabilityLevel` of every name in ``qdash.plugin_sdk.__all__``, read-only."""

TESTING_API_STABILITY: Final[Mapping[str, StabilityLevel]] = _classify(
    {
        # The conformance kit adds checks as the contract grows, so a plugin test suite that
        # passes today may see a new failure after a minor SDK release.
        "experimental": frozenset(
            {
                "DEFAULT_FORBIDDEN_IMPORTS",
                "ConformanceReport",
                "IdleSchedulingContext",
                "assert_backend_conforms",
                "assert_backend_thread_safe",
                "assert_knowledge_conforms",
                "assert_manifest_conforms",
                "assert_plugin_entry_point_isolation",
                "assert_task_catalog_conforms",
                "assert_task_conforms",
                "assert_valid_plugin_spec",
                "isolated_task_registry",
                "run_plugin_conformance",
            }
        ),
    }
)
"""The :data:`StabilityLevel` of every name in ``qdash.plugin_sdk.testing.__all__``."""


def get_api_stability(symbol_name: str) -> StabilityLevel:
    """Return the stability of the public SDK name ``symbol_name``.

    A ``_``-prefixed name is ``"internal"``: it is outside the contract wherever it lives.

    Raises:
        KeyError: ``symbol_name`` is neither ``_``-prefixed nor exported by
            ``qdash.plugin_sdk``.
    """
    if symbol_name.startswith("_"):
        return "internal"
    try:
        return PUBLIC_API_STABILITY[symbol_name]
    except KeyError:
        msg = f"{symbol_name!r} is not a public qdash.plugin_sdk name"
        raise KeyError(msg) from None


def symbols_by_stability(level: StabilityLevel) -> frozenset[str]:
    """Return every public ``qdash.plugin_sdk`` name classified as ``level``.

    ``"internal"`` names are never exported, so that level returns an empty set.
    """
    return frozenset(name for name, value in PUBLIC_API_STABILITY.items() if value == level)
