"""Workflow services use the chip topology's MUX mapping, not qid // 4."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, patch

import pytest

from qdash.common.execution_resources import ExecutionResourceScope
from qdash.common.mux_mapping import MuxMapping, MuxMappingError
from qdash.datamodel.calibration_spec import CalibrationSpec, CalibrationSpecTargets
from qdash.workflow.execution.barriers.mux_execution import (
    is_mux_representative,
    should_skip_task_for_qid,
)

if TYPE_CHECKING:
    from qdash.workflow.service.runtime import CalibrationRuntime

GROUPS = {9: ["0", "17", "5", "2"], 4: ["12", "3", "30", "7"]}


def _mapping() -> MuxMapping:
    return MuxMapping.from_groups(GROUPS)


def test_representative_is_local_slot_zero() -> None:
    mapping = _mapping()

    assert is_mux_representative("0", mapping)
    assert is_mux_representative("12", mapping)
    # qid 4 is the legacy MUX 1 representative, but not in this topology.
    with pytest.raises(MuxMappingError):
        is_mux_representative("4", mapping)
    assert not is_mux_representative("3", mapping)
    # Legacy mapping keeps qid % 4 and tolerates non-numeric IDs.
    assert is_mux_representative("8")
    assert not is_mux_representative("9")
    assert is_mux_representative("not-a-qid")


def test_mux_task_skip_uses_the_session_mapping() -> None:
    session = cast("CalibrationRuntime", SimpleNamespace(mux_mapping=_mapping()))

    with patch("qdash.workflow.calibtasks.instances.is_mux_task", return_value=True) as is_mux_task:
        assert not should_skip_task_for_qid("CheckResonatorSpectroscopy", "12", "qubex", session)
        assert should_skip_task_for_qid("CheckResonatorSpectroscopy", "17", "qubex", session)
    assert is_mux_task.call_count == 2

    with patch("qdash.workflow.calibtasks.instances.is_mux_task", return_value=False):
        # Non-MUX tasks never consult the mapping.
        broken = cast("CalibrationRuntime", SimpleNamespace())
        assert not should_skip_task_for_qid("CheckRabi", "17", "qubex", broken)


def test_mux_targets_pass_the_mapping_to_the_scheduler() -> None:
    from qdash.workflow.service.spec_conversion import resolve_target_qids

    mapping = _mapping()
    scheduler = MagicMock()
    scheduler.generate_from_mux.return_value.stages = [SimpleNamespace(qids=["0", "17", "5", "2"])]

    with patch(
        "qdash.workflow.service.spec_conversion.OneQubitScheduler", return_value=scheduler
    ) as scheduler_cls:
        qids = resolve_target_qids(
            CalibrationSpecTargets(mux_ids=[9]), "chip-x", mux_mapping=mapping
        )

    assert qids == ["0", "17", "2", "5"]
    assert scheduler_cls.call_args.kwargs["mux_mapping"] is mapping


def test_configure_all_derives_mux_ids_from_the_mapping() -> None:
    from qdash.workflow.service.barriers.box_setup import ConfigureAll

    service = cast(
        "CalibrationRuntime",
        SimpleNamespace(chip_id="chip-x", backend_name="qubex", mux_mapping=_mapping()),
    )

    mux_ids = ConfigureAll()._resolve_mux_ids(
        service, CalibrationSpecTargets(qids=["17", "3", "30"])
    )

    assert mux_ids == [4, 9]


def test_qubit_targets_outside_the_topology_fail() -> None:
    from qdash.workflow.service.barriers.box_setup import ConfigureAll

    service = cast(
        "CalibrationRuntime",
        SimpleNamespace(chip_id="chip-x", backend_name="qubex", mux_mapping=_mapping()),
    )

    with pytest.raises(MuxMappingError):
        ConfigureAll()._resolve_mux_ids(service, CalibrationSpecTargets(qids=["1"]))


def _spec(*steps: dict[str, Any]) -> CalibrationSpec:
    return CalibrationSpec.model_validate(
        {"spec_version": 3, "targets": {"qids": ["17"]}, "steps": list(steps)}
    )


def test_pipeline_plan_resolves_targets_with_the_mapping() -> None:
    from qdash.workflow.service.spec_conversion import plan_run_resources

    mapping = _mapping()
    calls: list[tuple[dict[str, Any], Any]] = []

    def scope(
        chip_id: str,
        parameters: dict[str, Any],
        *,
        wiring_path: Any = None,
        mux_mapping: Any = None,
    ):
        calls.append((parameters, mux_mapping))
        return ExecutionResourceScope(chip_id, (f"p{len(calls)}",))

    with patch(
        "qdash.workflow.service.spec_conversion.resolve_execution_resource_scope",
        scope,
    ):
        planned = plan_run_resources(
            "chip-x",
            _spec({"type": "ConfigureAll", "mux_ids": [9]}),
            mux_mapping=mapping,
        )

    assert [parameters for parameters, _ in calls] == [{"qids": ["17"]}, {"mux_ids": [9]}]
    assert all(used is mapping for _, used in calls)
    assert planned.resources == ("p1", "p2")


def test_pipeline_plan_reserves_the_chip_for_unresolvable_targets() -> None:
    from qdash.workflow.service.spec_conversion import plan_run_resources

    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": {"mux_ids": [0]},
            "steps": [{"type": "OneQubit", "tasks": [{"name": "CheckRabi"}]}],
        }
    )

    # MUX 0 is not in the mapping.
    planned = plan_run_resources("chip-x", spec, mux_mapping=_mapping())

    assert planned.exclusive


def _session() -> CalibrationRuntime:
    from qdash.workflow.execution.settings import GitHubPolicy, RuntimeSettings
    from qdash.workflow.service.runtime import CalibrationRuntime

    return CalibrationRuntime(
        RuntimeSettings(
            username="alice",
            chip_id="chip-x",
            project_id="project-1",
            backend_name="qubex_emulator",
            github=GitHubPolicy.disabled(),
        )
    )


def test_calib_session_scope_claims_chip_when_topology_is_unusable() -> None:
    session = _session()

    with patch(
        "qdash.workflow.service.topology.resolve_chip_mux_mapping",
        side_effect=MuxMappingError("Topology 'gone' not found"),
    ):
        assert session.topology.resource_scope({"qid": "0"}).exclusive
        with pytest.raises(MuxMappingError):
            _ = session.mux_mapping


def test_calib_session_scope_uses_the_resolved_mapping() -> None:
    session = _session()
    mapping = _mapping()

    with (
        patch(
            "qdash.workflow.service.topology.resolve_chip_mux_mapping",
            return_value=mapping,
        ) as resolve,
        patch(
            "qdash.workflow.service.topology.resolve_execution_resource_scope",
            return_value=ExecutionResourceScope("chip-x", ("mux:9",)),
        ) as scope,
    ):
        session.topology.resource_scope({"qid": "17"})
        session.topology.resource_scope({"qid": "0"})

    resolve.assert_called_once_with("project-1", "chip-x")
    assert scope.call_args.kwargs["mux_mapping"] is mapping
