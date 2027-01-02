"""Verify the separate health-check template and its EF measurement settings."""

from pathlib import Path

import pytest

from qdash.api.services.flow.templates import TemplateCatalog
from qdash.datamodel.calibration_spec import step_name
from qdash.workflow import sweep
from qdash.workflow.service.calibration_flow import session_name_of
from qdash_qubex.templates import qubit_health_check
from tests.qdash.workflow.calibration_session_fake import install_fake_session
from tests.qdash.workflow.task_call_helpers import settings


def test_health_check_appends_measurement_only_ef_after_coherence_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_session(monkeypatch, qubit_health_check)
    health = qubit_health_check.qubit_health_check(username="alice", chip_id="64Q", qids=["0"])

    (health_step,) = health["steps"]
    assert step_name(health_step) == "qubit_health_check"
    assert health_step.execution_mode == "parallel_by_round"

    ramsey, configure, chevron = health_step.tasks[-3:]
    assert ramsey.name == "CheckAdaptiveRamsey"
    assert ramsey.settings() == settings(
        run={
            "coarse_time_range": sweep.arange(0, 10_001, 100),
            "coarse_detuning": 0.001,
            "fine_time_range": sweep.arange(0, 50_001, 500),
            "fine_detuning": 0.0002,
            "interval": 384 * 1024,
        }
    )
    assert configure.name == "ConfigureEF"
    assert configure.settings() == settings(run={"configuration_mode": "ge-ef-cr"})
    assert chevron.name == "CheckEFChevron"
    assert chevron.settings() == settings(
        run={
            "detuning_range": sweep.linspace(-0.05, 0.05, 41),
            "time_range": sweep.range(0, 257, 8),
            "shots": 256,
            "interval": 256 * 1024,
        },
        update_calibration_parameters=False,
    )


def test_health_check_has_its_own_catalog_entry() -> None:
    module_file = qubit_health_check.__file__
    assert module_file is not None
    catalog = TemplateCatalog(templates_dir=Path(module_file).parent)

    assert catalog.get_template("coherence_check").name == "Coherence Check"
    health = catalog.get_template("qubit_health_check")
    assert health.name == session_name_of(qubit_health_check.qubit_health_check)
    assert health.filename == "qubit_health_check.py"
    assert health.function_name == "qubit_health_check"
    assert health.code == Path(module_file).read_text(encoding="utf-8")
