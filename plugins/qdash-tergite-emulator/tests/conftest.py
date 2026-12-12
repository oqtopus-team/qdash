from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from fake_session import FakeTergiteSession

# Importing qdash.workflow connects to MongoDB unless ENV=test, as in QDash's own tests.
os.environ["ENV"] = "test"


class CalibrationStore:
    """Stored calibration of each qid, shaped like QubitDocument.data.

    It is the ``CalibrationDataProvider`` QDash would bind to the backend for an execution.
    """

    def __init__(self) -> None:
        self.data: dict[str, dict[str, dict[str, object]]] = {}

    def get_qubit_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return self.data.get(qid, {})

    def get_coupling_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return self.data.get(qid, {})

    def publish(self, qid: str, outputs: dict[str, Any]) -> None:
        record = self.data.setdefault(qid, {})
        for name, model in outputs.items():
            record[name] = {"value": model.value, "error": model.error, "unit": model.unit}


@pytest.fixture
def store() -> CalibrationStore:
    return CalibrationStore()


@pytest.fixture
def sessions() -> list[FakeTergiteSession]:
    return []


@pytest.fixture
def make_backend(store, sessions):
    from fake_session import FakeTergiteSession

    from qdash_tergite_emulator.backend import TergiteEmulatorBackend, TergiteEmulatorOptions

    def factory(**backend_options: object) -> TergiteEmulatorBackend:
        def open_session(options: TergiteEmulatorOptions) -> FakeTergiteSession:
            session = FakeTergiteSession(options)
            sessions.append(session)
            return session

        backend = TergiteEmulatorBackend(
            {"chip_id": "emu", "project_id": "p", "backend_options": backend_options},
            session_factory=open_session,
        )
        backend.bind_calibration_data_provider(store)
        return backend

    return factory
