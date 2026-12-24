"""The base class of the ``minimal_lab`` backend's tasks.

A task validates its run and builds its experiment in one place,
:meth:`MinimalLabTask.build_request`, which ``prepare_run`` calls before anything is measured.
Its ``run`` builds the request again, runs it through the session, and returns the
:class:`~qdash_minimal_lab.backend.experiment.ExperimentResult` as its ``raw_result``. The base class
hands that to QDash as ``PreFitRawData`` in :meth:`MinimalLabTask.extract_raw_data`, before
``postprocess``, so the measured signal and its sweep are saved even when the fit is rejected
or ``postprocess`` raises.
"""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING, Any

import numpy as np
from qdash.plugin_sdk import BaseBackend, BaseTask, PreFitRawData, RunResult
from typing_extensions import override

from qdash_minimal_lab.backend.adapter import (
    MinimalLabBackend,
)
from qdash_minimal_lab.backend.experiment import ExperimentResult
from qdash_minimal_lab.manifest import BACKEND_NAME

if TYPE_CHECKING:
    from qdash_minimal_lab.backend.config import (
        MinimalLabConfig,
    )
    from qdash_minimal_lab.backend.experiment import ExperimentRequest
    from qdash_minimal_lab.backend.session import (
        MinimalLabSession,
    )


class MinimalLabTask(BaseTask):
    """Base class of the ``minimal_lab`` tasks; registers no task itself.

    Tasks keep the SDK's default ``resolve_inputs``, which resolves each ``input_spec``
    declaration from the qubit's stored calibration. A subclass implements
    :meth:`build_request`, which checks its resolved inputs and run parameters and builds its
    experiment, ``run``, which runs that request through :meth:`session`, and
    ``postprocess``.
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
    def experiment_result(run_result: RunResult) -> ExperimentResult:
        """Return the measurement ``run`` returned.

        Raises:
            TypeError: If ``run_result`` does not hold an ``ExperimentResult``.
        """
        result = run_result.raw_result
        if not isinstance(result, ExperimentResult):
            msg = f"Expected an ExperimentResult, got {type(result).__name__}"
            raise TypeError(msg)
        return result

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Check the run by building its request before anything is measured.

        It reads only the configuration: it never connects the backend or claims the
        controller, so an invalid run fails before it waits for hardware.
        """
        self.build_request(self.lab_backend(backend).config, qid)

    @abstractmethod
    def build_request(
        self,
        config: MinimalLabConfig,
        qid: str,
    ) -> ExperimentRequest:
        """Check the resolved inputs and run parameters and build the experiment request.

        It only validates and builds: it never connects the backend or claims the
        controller, because ``prepare_run`` calls it to fail an invalid run early.

        Raises:
            ValueError: If the resolved inputs or run parameters cannot run.
        """

    @override
    def extract_raw_data(self, backend: BaseBackend, qid: str, run_result: RunResult) -> list[Any]:
        """Save the measured signal and its sweep before the fit, so a rejected fit keeps them."""
        result = self.experiment_result(run_result)
        return [
            PreFitRawData(
                target=result.qid,
                data=np.asarray(result.signal),
                axes={result.axis: np.asarray(result.sweep)},
                source_type=f"{BACKEND_NAME}.{result.experiment}",
            )
        ]
