"""A plugin that contributes one scheduling policy, from its entry point to the hardware.

The package written here is all a lab needs: a policy of a few lines that imports nothing of
QDash, and a ``PluginSpec`` that names it. A workflow step then asks for it by name.
"""

from __future__ import annotations

import sys
import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.plugin_sdk import BatchSpec, SchedulingOp, SchedulingPolicySpec
from qdash.plugin_sdk.stability import PUBLIC_API_STABILITY
from qdash.plugin_sdk.testing import IdleSchedulingContext, assert_valid_plugin_spec
from qdash.repository.calibration_state import CalibrationTarget, InMemoryCalibrationStateStore
from qdash.workflow.core import HardwareProfile
from qdash.workflow.execution import run_spec
from qdash.workflow.planning import PlanningContext
from qdash.workflow.planning.registry import list_scheduling_policies
from tests.qdash.workflow.core.helpers import line_device
from tests.qdash.workflow.execution.test_session import (
    CHIP,
    PROJECT,
    Recording,
    execution,
    session,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from contextlib import AbstractContextManager
    from pathlib import Path

    from tests.compatibility.conftest import FrozenEnv

PACKAGE = "order_lab"
QIDS = ("0", "1", "2")
POLICY = """
class LastTargetFirst:
    name = "last-target-first"

    def select(self, ready, context):
        return sorted(ready, key=lambda op: -int(op.target))
"""
PLUGIN = """
from qdash.plugin_sdk import PluginSpec, SchedulingPolicySpec

PLUGIN = PluginSpec(
    id="order-lab",
    name="Order Lab",
    version="0.1.0",
    sdk_api_version="1.5.0",
    scheduling_policies=(
        SchedulingPolicySpec("last-target-first", "order_lab.policies:LastTargetFirst"),
    ),
)
"""


@pytest.fixture
def installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, frozen_env: FrozenEnv
) -> Iterator[None]:
    """QDash with only this plugin installed, through its entry point."""
    package = tmp_path / "site" / PACKAGE
    package.mkdir(parents=True)
    for name, source in {"__init__": "", "policies": POLICY, "plugin": PLUGIN}.items():
        (package / f"{name}.py").write_text(textwrap.dedent(source), encoding="utf-8")
    monkeypatch.syspath_prepend(str(package.parent))
    frozen_env.install({"order-lab": f"{PACKAGE}.plugin:PLUGIN"})
    yield
    for name in [name for name in sys.modules if name.partition(".")[0] == PACKAGE]:
        del sys.modules[name]


def no_record(_segment: Any) -> AbstractContextManager[Any]:
    from contextlib import nullcontext

    return nullcontext(execution())


@pytest.mark.usefixtures("installed")
def test_a_step_runs_in_the_order_of_a_plugin_s_policy(tmp_path: Path) -> None:
    assert list_scheduling_policies()[-1] == "last-target-first"
    assert f"{PACKAGE}.policies" not in sys.modules
    step = {
        "type": "OneQubit",
        "step_id": "freq",
        "tasks": [{"name": "CheckFreq"}],
        "scheduling_policy": "last-target-first",
    }
    spec = CalibrationSpec.model_validate(
        {"spec_version": 4, "targets": {"qids": list(QIDS)}, "steps": [step]}
    )
    store, backend = InMemoryCalibrationStateStore(), Recording()
    for qid in QIDS:
        store.seed(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), {})
    running, _ = session(
        store,
        tmp_path,
        backend=backend,
        device=line_device(3, mux_size=1),
        profile=HardwareProfile("lab", max_batch_size=1),
        max_workers=1,
    )

    result = run_spec(
        spec,
        running,
        planning=PlanningContext(chip_id=CHIP, candidate_qids=frozenset(QIDS)),
        execution_factory=no_record,
        step_targets={"freq": list(QIDS)},
    )

    assert result.ok
    assert [event[2] for event in backend.events if event[0] == "run"] == ["2", "1", "0"]


@pytest.mark.usefixtures("installed")
def test_the_policy_is_checked_and_tested_without_a_server() -> None:
    from importlib import import_module

    assert_valid_plugin_spec(import_module(f"{PACKAGE}.plugin").PLUGIN, check_references=True)
    policy = import_module(f"{PACKAGE}.policies").LastTargetFirst()
    ready = (SchedulingOp("a", target="0"), SchedulingOp("b", target="2"))

    assert [op.op_id for op in policy.select(ready, IdleSchedulingContext())] == ["b", "a"]


def test_the_scheduling_policy_contract_is_additive_and_experimental() -> None:
    for name in (
        "SchedulingContext",
        "SchedulingOp",
        "SchedulingPolicy",
        "SchedulingPolicySpec",
        "SchedulingProposal",
    ):
        assert PUBLIC_API_STABILITY[name] == "experimental"
    # An op needs only its ID, and a runner written before groupings batches as it did.
    assert SchedulingOp("a").max_batch_size is None
    assert BatchSpec(max_targets=4).grouping == "any"
    assert SchedulingPolicySpec("my-order", "my_lab.order:Order").name == "my-order"
