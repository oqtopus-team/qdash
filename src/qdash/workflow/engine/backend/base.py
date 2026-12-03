from abc import ABC, abstractmethod
from contextlib import AbstractContextManager, nullcontext
from typing import TYPE_CHECKING, ClassVar, NotRequired, TypedDict

from qdash.workflow.engine.progress import ProgressPlan, ProgressReporter

if TYPE_CHECKING:
    from qdash.common.config.params_updater import ParamsUpdater
    from qdash.workflow.engine.config import CalibConfig
    from qdash.workflow.engine.task.types import TaskProtocol


class BackendSessionConfig(TypedDict):
    """The session config a calibration execution builds for its backend.

    ``muxes`` and ``configuration_mode`` are omitted, never set to ``None``, when
    the execution does not set them. Backends read their config as a plain
    mapping, so callers outside an execution may pass any subset of these keys
    plus backend-specific ones such as ``config_dir`` or ``params_dir``.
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


class BaseBackend(ABC):
    """Abstract base class for backend management."""

    name: str = "base"
    # Task backends whose results this backend persists; empty means only ``name``.
    supported_task_backends: ClassVar[tuple[str, ...]] = ()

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
        (``qdash.workflow.engine.backend.fake.faults``); hardware backends do nothing here.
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
