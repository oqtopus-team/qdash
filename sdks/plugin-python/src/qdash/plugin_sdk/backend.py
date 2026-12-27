"""The backend contract QDash executes calibration tasks through.

A plugin backend subclasses :class:`BaseBackend` and registers through an ``adapter`` entry
in QDash's ``config/app/plugins.yaml``. ``BaseBackend`` is the hardware-neutral contract;
behavior only some backends have, such as calibration notes, parameter files, control
layouts, or wiring files, is an opt-in capability from :mod:`qdash.plugin_sdk.capabilities`.
Hooks whose arguments are QDash server objects (execution configs, tasks) type them with
the structural protocols of :mod:`qdash.plugin_sdk.protocols`, so this package imports
without the QDash server.
"""

from abc import ABC, abstractmethod
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    NotRequired,
    Protocol,
    TypedDict,
    TypeVar,
    runtime_checkable,
)

from qdash.plugin_sdk.manifest import BackendCapability
from qdash.plugin_sdk.progress import ProgressPlan, ProgressReporter
from qdash.plugin_sdk.protocols import ExecutionConfigProtocol, TaskDescriptorProtocol

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.plugin_sdk.scheduler import OneQubitSchedulerPlugin, TwoQubitSchedulerPlugin
    from qdash.plugin_sdk.wiring import WiringIR

__all__ = [
    "BackendSessionConfig",
    "BaseBackend",
    "CalibrationDataProvider",
    "ConfigRepositoryLayout",
    "TaskResultParameters",
    "TaskResultProvider",
]

_CapabilityT = TypeVar("_CapabilityT", bound=BackendCapability)


class BackendSessionConfig(TypedDict):
    """The session config a calibration execution builds for its backend.

    Only ``chip_id`` is required, so a minimal backend or a unit test can build a session
    config with nothing else. A QDash calibration execution always sets ``task_type``,
    ``username``, ``qids``, ``chip_id`` and ``project_id``. ``default_run_parameters`` and
    ``backend_options`` are omitted, never set to ``None``, when they would be empty.

    ``default_run_parameters`` holds the execution's shared run values in canonical form
    (``{"name": {"value": ..., "value_type": ...}}``), for a backend whose session needs
    one of them before any task runs. ``backend_options`` carries backend-specific
    settings: the backend's ``options`` from ``config/app/plugins.yaml``, overridden by
    ``ExecutionConfig.backend_options`` keys, overridden by the execution's own ``muxes`` and
    ``configuration_mode``. Backends read their config as a plain mapping, so callers
    outside an execution may pass any subset of these keys plus backend-specific ones
    such as ``config_dir`` or ``params_dir``.
    """

    chip_id: str
    task_type: NotRequired[str]
    username: NotRequired[str]
    qids: NotRequired[list[str]]
    project_id: NotRequired[str | None]
    default_run_parameters: NotRequired[dict[str, Any]]
    backend_options: NotRequired[dict[str, Any]]


class ConfigRepositoryLayout(Protocol):
    """Where a backend keeps the files it syncs with the configuration repository.

    The repository holds one directory per chip with ``calibration/`` and
    ``params/`` subdirectories, as the GitHub pull and push tasks expect.
    """

    @property
    def config_base(self) -> "Path":
        """Local checkout of the configuration repository."""
        ...

    def calib_note_json(self, chip_id: str) -> "Path":
        """The chip's calibration note file."""
        ...

    def props_yaml(self, chip_id: str) -> "Path":
        """The chip's ``props.yaml``."""
        ...

    def params_yaml(self, chip_id: str) -> "Path":
        """The chip's ``params.yaml``."""
        ...

    def params_dir(self, chip_id: str) -> "Path":
        """The chip's parameter file directory."""
        ...


class CalibrationDataProvider(Protocol):
    """Read access to the stored calibration of the chip an execution runs on.

    Each method returns the parameters of one qubit or coupling keyed by parameter name;
    each value is a mapping with at least ``value`` and ``unit``. An unknown qid returns
    an empty mapping.
    """

    def get_qubit_calibration_data(self, qid: str) -> Mapping[str, Any]:
        """Stored calibration parameters of qubit ``qid``."""
        ...

    def get_coupling_calibration_data(self, qid: str) -> Mapping[str, Any]:
        """Stored calibration parameters of coupling ``qid``."""
        ...


class TaskResultParameters(TypedDict):
    """The parameters a stored task result recorded.

    Each maps a parameter name to a mapping with at least ``value``.
    """

    input_parameters: Mapping[str, Any]
    run_parameters: Mapping[str, Any]


@runtime_checkable
class TaskResultProvider(Protocol):
    """Read access to the stored task results of the project an execution runs in.

    A :class:`CalibrationDataProvider` may also implement this protocol; QDash's
    database-backed provider does. A test provider implements it only when the code
    under test reads earlier task results.
    """

    def get_task_result_parameters(self, task_id: str) -> TaskResultParameters | None:
        """Recorded parameters of task result ``task_id``, or ``None`` when it is unknown."""
        ...


class BaseBackend(ABC):
    """The hardware-neutral contract QDash runs calibration tasks through.

    A minimal backend sets ``name`` and implements ``connect()`` and ``get_instance()``;
    every other method has a default for a backend without a connection to release,
    stored calibration, or custom scheduling.

    The class methods below describe a backend before any instance exists, so the
    workflow can plan and schedule a run on any backend without naming it.

    Behavior only some backends offer is opt-in: list a capability from
    :mod:`qdash.plugin_sdk.capabilities` in ``capabilities``, or return it from
    ``get_capabilities`` when it needs the instance. They are
    :class:`~qdash.plugin_sdk.CalibrationNoteCapability` (calibration notes),
    :class:`~qdash.plugin_sdk.ParameterExportCapability` (writing accepted outputs to
    parameter files), :class:`~qdash.plugin_sdk.ConfigSyncCapability` (configuration
    repository sync), :class:`~qdash.plugin_sdk.SessionModeCapability` (control layouts),
    :class:`~qdash.plugin_sdk.BeforeTaskRunHook` (a check just before each task measures),
    :class:`~qdash.plugin_sdk.SharedResourceCapability` (a lease on shared lab resources),
    and :class:`~qdash.plugin_sdk.WiringCapability` (MUX constraints and wiring files).
    QDash resolves a capability on the class for class-level lookups, such as wiring paths
    and configuration sync, so list one in ``capabilities`` when it does not need the
    instance.
    """

    name: str = "base"
    # Task backends whose results this backend persists; empty means only ``name``.
    supported_task_backends: ClassVar[tuple[str, ...]] = ()
    # An optional override of the ``qdash-plugin-sdk`` contract version, as a literal such
    # as ``"1.0.0"``, for an adapter registered without a ``PluginSpec``; QDash refuses to
    # load an incompatible one. A backend a ``PluginSpec`` publishes inherits the spec's
    # version and leaves this ``None``. Never assign the imported ``PLUGIN_SDK_API_VERSION``,
    # which follows the installed SDK.
    sdk_api_version: ClassVar[str | None] = None
    # Optional behavior the backend offers, as ``BackendCapability`` values the workflow looks
    # up by type. Override ``get_capabilities`` to add ones that need the instance.
    capabilities: ClassVar[tuple[BackendCapability, ...]] = ()
    # Bound by QDash before an execution; a class-level default keeps subclasses that do
    # not call ``super().__init__()`` working.
    _calibration_data_provider: CalibrationDataProvider | None = None

    @classmethod
    def load_wiring_ir(cls, chip_id: str) -> "WiringIR | None":
        """The chip's wiring as a hardware-neutral ``WiringIR``, or ``None`` if there is none.

        A backend converts its native wiring here so the generic scheduler plugins can
        avoid hardware conflicts without reading the backend's format.
        """
        return None

    @classmethod
    def default_one_qubit_scheduler_plugin(cls) -> "OneQubitSchedulerPlugin | None":
        """The 1-qubit scheduler plugin a run uses when it names none.

        ``None``, the default, selects QDash's ``resource-conflict-1q`` plugin.
        """
        return None

    @classmethod
    def default_two_qubit_scheduler_plugin(cls) -> "TwoQubitSchedulerPlugin | None":
        """The 2-qubit scheduler plugin a run uses when it names none.

        ``None``, the default, selects QDash's ``resource-conflict-2q`` plugin.
        """
        return None

    @abstractmethod
    def connect(self) -> None:
        """Connect to the backend."""
        ...

    def disconnect(self) -> None:
        """Release resources held by the backend without opening a connection.

        The default does nothing; override it when ``connect()`` acquires resources.
        """

    @property
    def is_connected(self) -> bool:
        """Return whether the backend currently owns a live backend instance.

        QDash does not read it; the default reports ``False``.
        """
        return False

    def version(self) -> str:
        """Return the version of the backend; the default is ``"unknown"``."""
        return "unknown"

    @abstractmethod
    def get_instance(self) -> object:
        """Get the backend instance (e.g., Experiment object for qubex)."""
        msg = "This method should be implemented by subclasses."
        raise NotImplementedError(msg)

    def prepare_for_execution(self, config: ExecutionConfigProtocol, task_manager_id: str) -> None:
        """Prepare backend state for a calibration execution before the caller connects.

        ``config`` is an immutable view of the execution with only the fields of
        ``ExecutionConfigProtocol``. Backends that need files or validation in place before
        ``connect()`` override this; the default does nothing.
        """

    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        """Return the optional capabilities this backend instance offers.

        The default returns the class-level ``capabilities``; a backend whose capabilities
        depend on the instance or its session config overrides this method and keeps the
        class-level ones in the result.
        """
        return self.capabilities

    def get_capability(self, capability_type: type[_CapabilityT]) -> _CapabilityT | None:
        """Return the first capability of type ``capability_type``, or ``None`` without one."""
        for capability in self.get_capabilities():
            if isinstance(capability, capability_type):
                return capability
        return None

    def has_capability(self, capability_type: type[BackendCapability]) -> bool:
        """Whether the backend offers a capability of type ``capability_type``.

        This checks only that a capability of that type is registered, not any feature
        flag on it such as ``ConfigSyncCapability.supports_sync``; read the flags
        from :meth:`get_capability`.
        """
        return self.get_capability(capability_type) is not None

    def accepts_task(self, task: TaskDescriptorProtocol) -> bool:
        """Return whether this backend persists the results of ``task``."""
        return task.backend in (self.supported_task_backends or (self.name,))

    def bind_calibration_data_provider(self, provider: CalibrationDataProvider) -> None:
        """Give the backend read access to the stored calibration of its execution's chip.

        QDash binds a database-backed provider before ``prepare_for_execution`` when the
        execution names a project and a chip.
        """
        self._calibration_data_provider = provider

    def get_qubit_calibration_data(self, qid: str) -> Mapping[str, Any]:
        """Return the stored calibration parameters of qubit ``qid``.

        Without a bound provider, such as outside an execution, there is no stored data.
        """
        provider = self._calibration_data_provider
        return {} if provider is None else provider.get_qubit_calibration_data(qid)

    def get_coupling_calibration_data(self, qid: str) -> Mapping[str, Any]:
        """Return the stored calibration parameters of coupling ``qid``.

        Without a bound provider, such as outside an execution, there is no stored data.
        """
        provider = self._calibration_data_provider
        return {} if provider is None else provider.get_coupling_calibration_data(qid)

    def get_task_result_parameters(self, task_id: str) -> TaskResultParameters | None:
        """Return the parameters stored task result ``task_id`` recorded.

        ``None`` means the task result is unknown, no provider is bound, or the bound
        provider does not implement :class:`TaskResultProvider`.
        """
        provider = self._calibration_data_provider
        if not isinstance(provider, TaskResultProvider):
            return None
        return provider.get_task_result_parameters(task_id)

    def capture_progress(
        self,
        reporter: ProgressReporter,
        *,
        task_name: str,
        plan: ProgressPlan | None = None,
    ) -> AbstractContextManager[None]:
        """Capture task progress when supported by the backend."""
        return nullcontext()
