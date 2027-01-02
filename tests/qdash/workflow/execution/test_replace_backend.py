"""Replacing a session's backend moves its claims and batch bounds to the new one."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import BatchCapability
from qdash.workflow.core import HardwareProfile, TaskCall
from qdash.workflow.planning.lowering import device_from_backend

from ..core.fakes import QID_TO_MUX
from .test_session import (
    CHIP,
    Recording,
    calibration,
    disjoint_device,
    execution,
    plan_of,
    session,
    with_capabilities,
)

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.plugin_sdk import WiringIR


class Unwired(Recording):
    """A backend that describes no wiring."""

    @classmethod
    @override
    def load_wiring_ir(cls, chip_id: str) -> WiringIR | None:
        return None


class Unreadable(Recording):
    """A backend whose wiring cannot be read."""

    reads: ClassVar[list[str]] = []

    @classmethod
    @override
    def load_wiring_ir(cls, chip_id: str) -> WiringIR | None:
        raise OSError("the wiring is unreadable")


def test_the_device_follows_the_new_backend_with_the_run_s_muxes_and_couplings(
    tmp_path: Path,
) -> None:
    couplings = [("0", "1")]
    running, _ = session(calibration(q0=5.0), tmp_path, backend=Unwired(), couplings=couplings)
    assert not running.device.wiring

    new = Recording()
    running.replace_backend(new)

    assert running.backend is new
    assert running.device == device_from_backend(new, QID_TO_MUX, couplings=couplings, chip_id=CHIP)
    assert running.device.wiring and running.device.adjacency["0"] == {"1"}


def test_a_device_given_to_the_session_stays(tmp_path: Path) -> None:
    given = disjoint_device()
    running, _ = session(calibration(q0=5.0), tmp_path, device=given)

    running.replace_backend(Unwired())

    assert running.device is given


def test_a_requested_profile_is_bounded_by_each_backend_in_turn(tmp_path: Path) -> None:
    def backend(bound: int) -> Recording:
        found = with_capabilities(BatchCapability(max_one_qubit_batch=bound))
        assert isinstance(found, Recording)
        return found

    requested = HardwareProfile.from_capability(BatchCapability(max_one_qubit_batch=8))
    running, _ = session(calibration(q0=5.0), tmp_path, backend=backend(2), profile=requested)
    sizes = [running.profile.max_batch_size]
    for bound in (4, 64):
        running.replace_backend(backend(bound))
        sizes.append(running.profile.max_batch_size)

    # The narrower backends never narrow what the caller asked for.
    assert sizes == [2, 4, 8]


def test_a_backend_whose_wiring_cannot_be_read_changes_nothing(tmp_path: Path) -> None:
    running, _ = session(calibration(q0=5.0), tmp_path)
    before = (running.backend, running.device, running.profile)

    with pytest.raises(OSError, match="unreadable"):
        running.replace_backend(Unreadable())

    after = (running.backend, running.device, running.profile)
    assert all(new is old for new, old in zip(after, before, strict=True))


def test_the_new_backend_s_session_is_set_up_before_its_first_batch(tmp_path: Path) -> None:
    old, new = Recording(), Recording()
    running, _ = session(calibration(q0=5.0), tmp_path, backend=old, session_reuse="safe")
    plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq", update_params=False)]))
    assert running.run(plan, execution_record=execution()).ok
    measured = list(old.events)

    running.replace_backend(new)
    assert running.run(plan, execution_record=execution("20261230-002")).ok

    kinds = [event[0] for event in new.events]
    assert "connect" in kinds and kinds.index("connect") < kinds.index("run")
    assert old.events == measured
