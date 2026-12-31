"""execution_mode on one-qubit steps, flow templates and strategies."""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast, get_type_hints

import pytest
from pydantic import TypeAdapter, ValidationError

from qdash.datamodel.one_qubit_execution_mode import ONE_QUBIT_EXECUTION_MODES
from qdash.datamodel.task_call import TaskCall
from qdash.workflow.service._internal.execution import one_qubit_strategy as strategy_module
from qdash.workflow.service.steps import (
    BringUp,
    ConfigureAll,
    OneQubit,
)
from qdash.workflow.service.steps.sequence import StepContext
from qdash.workflow.service.targets import MuxTargets
from tests.qdash.workflow.calibration_session_fake import install_fake_session
from tests.qdash.workflow.template_modules import import_template

if TYPE_CHECKING:
    from qdash.datamodel.one_qubit_execution_mode import OneQubitExecutionMode
    from qdash.workflow.service._internal.runtime import CalibrationRuntime

# Names used before the rename; they are no longer accepted anywhere.
REMOVED = ["synchronized", "scheduled", "serial"]
RABI = [TaskCall(name="CheckRabi")]

STEP_BUILDERS = [
    lambda **kw: OneQubit(tasks=RABI, **kw),
    lambda **kw: BringUp(tasks=RABI, **kw),
]
STEP_IDS = ["OneQubit", "BringUp"]


# ---------------------------------------------------------------------------
# Strategy registry
# ---------------------------------------------------------------------------


def test_registry_maps_every_execution_mode_to_its_strategy() -> None:
    assert {
        "parallel_by_round": strategy_module.OneQubitParallelByRoundStrategy,
        "parallel_by_mux": strategy_module.OneQubitParallelByMuxStrategy,
        "simultaneous_spectroscopy": strategy_module.OneQubitSimultaneousSpectroscopyStrategy,
        "sequential": strategy_module.OneQubitSequentialStrategy,
        "parallel_batch": strategy_module.OneQubitParallelBatchStrategy,
    } == strategy_module.ONE_QUBIT_STRATEGIES
    assert set(strategy_module.ONE_QUBIT_STRATEGIES) == set(ONE_QUBIT_EXECUTION_MODES)


@pytest.mark.parametrize("mode", ONE_QUBIT_EXECUTION_MODES)
def test_get_strategy_returns_the_registered_strategy(mode: OneQubitExecutionMode) -> None:
    strategy = strategy_module.get_one_qubit_strategy(mode)
    assert type(strategy) is strategy_module.ONE_QUBIT_STRATEGIES[mode]


@pytest.mark.parametrize("value", [*REMOVED, "fast"])
def test_get_strategy_rejects_removed_and_unknown_names(value: str) -> None:
    with pytest.raises(ValueError, match="Valid execution modes"):
        strategy_module.get_one_qubit_strategy(value)


# ---------------------------------------------------------------------------
# Step classes
# ---------------------------------------------------------------------------


def test_step_defaults_are_unchanged() -> None:
    assert OneQubit(tasks=RABI).execution_mode == "parallel_by_round"
    assert BringUp().execution_mode == "parallel_by_mux"


@pytest.mark.parametrize("mode", ONE_QUBIT_EXECUTION_MODES)
@pytest.mark.parametrize("build", STEP_BUILDERS, ids=STEP_IDS)
def test_steps_accept_every_canonical_mode(build: Any, mode: str) -> None:
    assert build(execution_mode=mode).execution_mode == mode


@pytest.mark.parametrize("value", [*REMOVED, "fast"])
@pytest.mark.parametrize("build", STEP_BUILDERS, ids=STEP_IDS)
def test_steps_reject_removed_and_unknown_names(build: Any, value: str) -> None:
    with pytest.raises(ValueError, match=f"Unknown execution_mode {value!r}"):
        build(execution_mode=value)


@pytest.mark.parametrize("build", STEP_BUILDERS, ids=STEP_IDS)
def test_steps_no_longer_take_a_mode_keyword(build: Any) -> None:
    with pytest.raises(TypeError, match="mode"):
        build(mode="parallel_by_mux")


def test_only_simultaneous_spectroscopy_connects_the_owner_runtime() -> None:
    # The two hardware modes are the only ones the step runtime runs.
    assert OneQubit(tasks=RABI, execution_mode="parallel_batch").connect_parent_backend is False
    assert OneQubit(tasks=RABI, execution_mode="simultaneous_spectroscopy").connect_parent_backend


@pytest.mark.parametrize("mode", ["parallel_by_round", "parallel_by_mux", "sequential"])
def test_the_step_runtime_refuses_a_scheduled_mode(mode: OneQubitExecutionMode) -> None:
    session = SimpleNamespace(chip_id="64Qv3", plan_digest=None)

    with pytest.raises(RuntimeError, match="runs on the scheduler"):
        OneQubit(tasks=RABI, execution_mode=mode).execute(
            cast("CalibrationRuntime", session), MuxTargets(mux_ids=[0]), StepContext()
        )


@pytest.mark.parametrize("mode", ["parallel_batch", "simultaneous_spectroscopy"])
def test_execute_dispatches_the_strategy_of_its_mode(
    monkeypatch: pytest.MonkeyPatch, mode: OneQubitExecutionMode
) -> None:
    requested: list[str] = []

    class FakeStrategy:
        def execute(self, session: Any, config: Any) -> dict[str, Any]:
            return {}

    def fake_get(execution_mode: str) -> FakeStrategy:
        requested.append(execution_mode)
        return FakeStrategy()

    monkeypatch.setattr(strategy_module, "get_one_qubit_strategy", fake_get)
    logger = SimpleNamespace(info=lambda *_: None, warning=lambda *_: None)
    monkeypatch.setattr("qdash.workflow.service.steps.one_qubit.get_run_logger", lambda: logger)
    session = SimpleNamespace(chip_id="64Qv3", plan_digest=None)

    OneQubit(tasks=RABI, execution_mode=mode).execute(
        cast("CalibrationRuntime", session), MuxTargets(mux_ids=[0]), StepContext()
    )

    assert requested == [mode]


# ---------------------------------------------------------------------------
# Flow templates
# ---------------------------------------------------------------------------

TEMPLATES = {
    "simple": ("simple_calibration", {"mux_ids": [0]}),
    "check_waveform": ("check_waveform", {"mux_ids": [0]}),
    "coherence_limit": ("coherence_limit", {"mux_ids": [0]}),
    "qubex_emulator": ("qubex_emulator_calibration", {"mux_ids": [0]}),
    "bringup": ("bringup", {"mux_ids": [0]}),
    "box_setup": ("box_setup", {"mux_ids": [0]}),
    "bringupv2": ("bringupv2", {"mux_ids": [0]}),
}


def _flow(monkeypatch: pytest.MonkeyPatch, name: str) -> Any:
    module = import_template(name)
    fake = install_fake_session(monkeypatch, module)
    original_run = fake.run

    def run_steps(self: Any, *args: Any, **kwargs: Any) -> list[Any]:
        # The runtime steps the worker builds from the template's definitions.
        steps: list[Any] = original_run(self, *args, **kwargs)["steps"]
        return steps

    monkeypatch.setattr(fake, "run", run_steps)
    return getattr(module, TEMPLATES[name][0])


def _template(monkeypatch: pytest.MonkeyPatch, name: str) -> Any:
    flow = _flow(monkeypatch, name)
    fn = getattr(flow, "fn", flow)

    def run(**kwargs: Any) -> str:
        steps = fn(username="alice", chip_id="64Q", **TEMPLATES[name][1], **kwargs)
        # ConfigureAll has no execution mode; the first measurement step carries it.
        measured = next(step for step in steps if not isinstance(step, ConfigureAll))
        return str(measured.execution_mode)

    return run


@pytest.mark.parametrize("name", sorted(TEMPLATES))
def test_template_default_stays_parallel_by_mux(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    run = _template(monkeypatch, name)
    assert run() == "parallel_by_mux"
    assert run(execution_mode="parallel_by_round") == "parallel_by_round"
    assert run(execution_mode="sequential") == "sequential"


@pytest.mark.parametrize("name", sorted(TEMPLATES))
def test_template_rejects_removed_names_and_the_mode_parameter(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    run = _template(monkeypatch, name)
    # The step definitions reject it as the pipeline spec does.
    with pytest.raises(ValueError, match="execution_mode"):
        run(execution_mode="scheduled")
    with pytest.raises(TypeError, match="mode"):
        run(mode="parallel_by_mux")


@pytest.mark.parametrize("name", sorted(TEMPLATES))
def test_flow_run_parameter_type_rejects_removed_names(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Flow-run parameters are validated against the execution_mode annotation.

    Prefect builds a Pydantic model from the flow signature; Prefect itself is
    mocked in these tests, so validate the annotation directly.
    """
    flow = _flow(monkeypatch, name)
    fn = getattr(flow, "fn", flow)
    parameters = inspect.signature(fn).parameters
    assert "mode" not in parameters
    assert parameters["execution_mode"].default == "parallel_by_mux"
    adapter = TypeAdapter(get_type_hints(fn)["execution_mode"])
    for mode in ONE_QUBIT_EXECUTION_MODES:
        assert adapter.validate_python(mode) == mode
    for old in REMOVED:
        with pytest.raises(ValidationError):
            adapter.validate_python(old)
