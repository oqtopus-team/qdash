"""The base class of the ``minimal_lab`` backend's tasks.

Every task's ``run`` returns the session's :class:`~qdash_minimal_lab.backend.experiment.Acquisition` as its
``raw_result``. The base class hands it to QDash as ``PreFitRawData`` in
:meth:`MinimalLabTask.extract_raw_data`, before ``postprocess``, so the measured signal and its
sweep are saved even when the fit is rejected or ``postprocess`` raises.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
from qdash.plugin_sdk import BaseBackend, BaseTask, PreFitRawData, RunResult
from typing_extensions import override

from qdash_minimal_lab.backend.adapter import (
    MinimalLabBackend,
)
from qdash_minimal_lab.backend.experiment import Acquisition
from qdash_minimal_lab.manifest import BACKEND_NAME

if TYPE_CHECKING:
    from qdash_minimal_lab.backend.config import (
        MinimalLabConfig,
    )
    from qdash_minimal_lab.backend.session import (
        MinimalLabSession,
    )


class MinimalLabTask(BaseTask):
    """Base class of the ``minimal_lab`` tasks; registers no task itself.

    Tasks keep the SDK's default ``preprocess``, which resolves each ``input_spec``
    declaration from the qubit's stored calibration. A subclass checks its resolved inputs
    and run parameters in :meth:`validate_run`, which runs before anything is measured.
    """

    backend: str = BACKEND_NAME
    name: str = ""

    @staticmethod
    def lab_backend(backend: BaseBackend) -> MinimalLabBackend:
        """Return ``backend`` as the backend these tasks need.

        Raises:
            TypeError: If the task runs on another backend.
        """
        if not isinstance(backend, MinimalLabBackend):
            msg = f"{BACKEND_NAME} tasks need their own backend, got {type(backend).__name__}"
            raise TypeError(msg)
        return backend

    def session(self, backend: BaseBackend) -> MinimalLabSession:
        """The connected controller session of ``backend``."""
        return self.lab_backend(backend).get_instance()

    @staticmethod
    def acquisition(run_result: RunResult) -> Acquisition:
        """Return the measurement ``run`` returned.

        Raises:
            TypeError: If ``run_result`` does not hold an ``Acquisition``.
        """
        result = run_result.raw_result
        if not isinstance(result, Acquisition):
            msg = f"Expected an Acquisition, got {type(result).__name__}"
            raise TypeError(msg)
        return result

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Check the run against the backend configuration before it is measured.

        It reads only the configuration: it never connects the backend or claims the
        controller, so an invalid run fails before it waits for hardware.
        """
        self.validate_run(self.lab_backend(backend).config, qid)

    def validate_run(self, config: MinimalLabConfig, qid: str) -> None:
        """Raise ``ValueError`` if the resolved inputs and run parameters cannot run.

        The default accepts every run.
        """

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Save the measured signal and its sweep before the fit, so a rejected fit keeps them."""
        acquisition = self.acquisition(run_result)
        return [
            PreFitRawData(
                target=acquisition.qid,
                data=np.asarray(acquisition.signal),
                axes={acquisition.axis: np.asarray(acquisition.sweep)},
                source_type=f"{BACKEND_NAME}.{acquisition.experiment}",
            )
        ]
