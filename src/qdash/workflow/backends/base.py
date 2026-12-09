from abc import ABC, abstractmethod
from contextlib import AbstractContextManager, nullcontext
from typing import TYPE_CHECKING, Any, ClassVar, NotRequired, Protocol, TypedDict

from qdash.workflow.engine.progress import ProgressPlan, ProgressReporter

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.common.config.params_updater import ParamsUpdater
    from qdash.common.mux_mapping import MuxMapping
    from qdash.workflow.engine.config import CalibConfig
    from qdash.workflow.engine.task.types import TaskProtocol


class BackendSessionConfig(TypedDict):
    """The session config a calibration execution builds for its backend.

    ``muxes``, ``configuration_mode`` and ``backend_options`` are omitted, never
    set to ``None``, when the execution does not set them. ``backend_options``
    carries backend-specific settings: the backend's ``options`` from
    ``config/app/backend.yaml``, with ``CalibConfig.backend_options`` keys
    overriding them. Backends read their config as a plain mapping, so callers outside
    an execution may pass any subset of these keys plus backend-specific ones
    such as ``config_dir`` or ``params_dir``.
    """

    task_type: str
    username: str
    qids: list[str]
    note_path: str
    chip_id: str
    classifier_dir: str
    project_id: str | None
    readout_duration: float
    muxes: NotRequired[list[int]]
    configuration_mode: NotRequired[str]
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


class BaseBackend(ABC):
    """Abstract base class for backend management.

    The class methods below describe a backend before any instance exists, so
    the workflow can plan, validate and schedule a run on any backend without
    naming it. Their defaults suit a backend without MUX constraints, wiring
    file, configuration repository or control layouts.
    """

    name: str = "base"
    # Task backends whose results this backend persists; empty means only ``name``.
    supported_task_backends: ClassVar[tuple[str, ...]] = ()
    # Whether an execution needs a resolvable chip topology that passes
    # ``validate_mux_mapping`` before it reserves hardware. Without it, an
    # unusable topology only disables MUX-level scheduling.
    requires_mux_mapping: ClassVar[bool] = False

    @classmethod
    def validate_mux_mapping(cls, mapping: "MuxMapping") -> None:
        """Raise ``MuxMappingError`` if this backend cannot drive ``mapping``.

        The default accepts any valid mapping.
        """

    @classmethod
    def default_wiring_config_path(cls, chip_id: str) -> "Path | None":
        """The chip's ``wiring.yaml`` for the schedulers, or ``None`` if the backend has none."""
        return None

    @classmethod
    def resource_wiring_path(cls, chip_id: str) -> "Path | None":
        """The chip's ``wiring.yaml`` that execution locks read, or ``None`` if there is none.

        Without one, a run with MUX targets claims the whole chip. The API's
        ``BackendCapabilities.wiring_path`` must resolve the same file for the
        deployment's default backend, because the API reserves the scope a run
        later claims.
        """
        return None

    @classmethod
    def config_repository_layout(cls) -> ConfigRepositoryLayout | None:
        """Files this backend syncs with the GitHub configuration repository.

        ``None``, the default, means the backend does not sync configuration,
        so GitHub pull and push are disabled for its runs.
        """
        return None

    @classmethod
    def supports_config_sync(cls) -> bool:
        """Whether runs on this backend may pull and push the configuration repository."""
        return cls.config_repository_layout() is not None

    @classmethod
    def synced_config_layout(cls) -> ConfigRepositoryLayout | None:
        """The layout GitHub pull and push use, or ``None`` when this backend does not sync.

        A backend may declare a layout and still override ``supports_config_sync``
        to return ``False``; every sync path reads the layout through here so both
        hooks are honored.
        """
        if not cls.supports_config_sync():
            return None
        return cls.config_repository_layout()

    @classmethod
    def default_configuration_mode(cls) -> str | None:
        """Control layout a session uses when the run sets none; ``None`` keeps the backend's."""
        return None

    @classmethod
    def task_configuration_mode(cls, task_name: str) -> str | None:
        """Control layout a single-task run of ``task_name`` needs, or ``None`` for any."""
        return None

    @abstractmethod
    def connect(self) -> None: ...

    """Connect to the backend."""

    @abstractmethod
    def disconnect(self) -> None:
        """Release resources held by the backend without opening a connection."""
        ...

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        """Return whether the backend currently owns a live backend instance."""
        ...

    @abstractmethod
    def version(self) -> str:
        """Return the version of the backend."""
        msg = "This method should be implemented by subclasses."
        raise NotImplementedError(msg)

    @abstractmethod
    def get_instance(self) -> object:
        """Get the backend instance (e.g., Experiment object for qubex)."""
        msg = "This method should be implemented by subclasses."
        raise NotImplementedError(msg)

    def prepare_for_execution(self, config: "CalibConfig", task_manager_id: str) -> None:
        """Prepare backend state for a calibration execution before the caller connects.

        Backends that need files or validation in place before ``connect()``
        override this; the default does nothing.
        """

    def accepts_task(self, task: "TaskProtocol") -> bool:
        """Return whether this backend persists the results of ``task``."""
        return task.backend in (self.supported_task_backends or (self.name,))

    def create_params_updater(self, chip_id: str | None = None) -> "ParamsUpdater | None":
        """Return the writer for this backend's parameter files, or ``None`` if it has none."""
        return None

    def before_task_run(self, task_name: str, qid: str) -> None:
        """Run just before a task measures; a backend may refuse the run by raising.

        Only the fake backend overrides it, for opt-in validation faults
        (``qdash.workflow.backends.fake.faults``); hardware backends do nothing here.
        """

    def capture_progress(
        self,
        reporter: ProgressReporter,
        *,
        task_name: str,
        plan: ProgressPlan | None = None,
    ) -> AbstractContextManager[None]:
        """Capture task progress when supported by the backend."""
        return nullcontext()

    def save_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
    ) -> None:
        """Save calibration note. Override in subclasses that support notes."""

    def update_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
        qid: str | None = None,
    ) -> None:
        """Update calibration note. Override in subclasses that support notes."""
