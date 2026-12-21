from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

    from fake_laboneq import FakeLab

# Importing qdash.workflow connects to MongoDB unless ENV=test, as in QDash's own tests.
os.environ["ENV"] = "test"


@pytest.fixture
def lab() -> FakeLab:
    from fake_laboneq import FakeLab

    return FakeLab()


@pytest.fixture
def qpu_path(tmp_path: Path) -> Path:
    """A private copy of the example QPU a test may edit or export from."""
    from helpers import QPU

    path = tmp_path / "baseline" / "qpu.json"
    path.parent.mkdir()
    path.write_text(QPU.read_text(encoding="utf-8"), encoding="utf-8")
    return path


@pytest.fixture
def make_backend(lab):
    """Build a backend whose default runtime runs on the fake LabOne Q API."""
    from fake_laboneq import fake_api
    from helpers import backend_options

    from qdash_laboneq.backend import LabOneQBackend
    from qdash_laboneq.backend.runtime import open_laboneq_runner

    def factory(mode: str = "emulation", **overrides: object) -> LabOneQBackend:
        return LabOneQBackend(
            {
                "chip_id": "laboneq-chip",
                "project_id": "p",
                "backend_options": backend_options(mode, **overrides),
            },
            runner_factory=lambda options, setup: open_laboneq_runner(
                options, setup, api=fake_api(lab)
            ),
            native_loader=lambda: None,
        )

    return factory
