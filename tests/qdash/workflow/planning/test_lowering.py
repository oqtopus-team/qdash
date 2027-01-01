"""Plugin tasks, backends, and QDash task calls adapted to V2 plans and devices."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

import pytest

from qdash.calibration import TaskCall as SdkTaskCall
from qdash.datamodel.task_call import TaskCall as WorkerTaskCall
from qdash.plugin_sdk import InputParameterSpec, OutputParameterSpec
from qdash.workflow.core import TaskCall
from qdash.workflow.core.resources import CHIP_SCOPE, Claim
from qdash.workflow.planning import device_from_backend, plan_from_calls, task_spec_from_base_task

from ..core._sim_crosstalk import distance
from ..core.fakes import (
    CW,
    FREQ,
    QID_TO_MUX,
    REGISTRY,
    CheckAmplitude,
    CheckCR,
    CheckFreq,
    FakeBackend,
    Publishing,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


class PublishingCR(CheckCR):
    name = "PublishingCR"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "cr_amplitude": OutputParameterSpec(),
        "control_shift": OutputParameterSpec(
            qid_role="control", publish_targets=("control_shift", "drive_shift")
        ),
    }


def test_task_spec_reflects_plugin_declarations():
    single = task_spec_from_base_task(CheckFreq)
    assert single.reads == (FREQ,)
    assert single.writes == (FREQ,)
    assert single.roles == ("drive", "readout")
    assert not single.fusable
    assert single.outputs_optional
    fused = task_spec_from_base_task(CheckAmplitude)
    assert fused.fusable
    assert fused.writes == ("amplitude",)
    coupling = task_spec_from_base_task(CheckCR, mode="cr")
    assert coupling.reads == (f"control.{FREQ}", f"target.{FREQ}")
    # Outputs are stored on the coupling itself, as V1's ResultSaver stores them; only
    # inputs read the control or target qubit.
    assert coupling.writes == ("cr_amplitude", "control_shift")
    assert coupling.mode == "cr"

    class MuxLevel(CheckFreq):
        name = "MuxLevel"
        is_mux_level = True

    with pytest.raises(ValueError, match="MUX-level"):
        task_spec_from_base_task(MuxLevel)


def test_inputs_that_void_no_output_are_read_but_left_out_of_validity_inputs():
    class Probe(CheckCR):
        name = "Probe"
        input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
            "drive": InputParameterSpec.required_database(
                qid_role="control",
                fallback_parameter_names=("bare_drive",),
                invalidates_outputs=False,
            ),
            "readout": InputParameterSpec.required_database(
                parameter_aliases=("old_readout",),
                # A name the provenance-only input also reads stays with this one's lookup.
                fallback_parameter_names=("drive",),
                qid_role="control",
            ),
        }

    spec = task_spec_from_base_task(Probe)
    lookup = ("control.readout", "control.old_readout", "control.drive")
    assert spec.reads == ("control.drive", "control.bare_drive", *lookup[:2])
    assert spec.validity_inputs == (lookup,)
    # Without such an input nothing is declared: every read counts.
    assert task_spec_from_base_task(CheckCR).validity_inputs is None


def test_device_from_backend_uses_wiring_or_stays_unmapped():
    backend = FakeBackend()
    device = device_from_backend(backend, QID_TO_MUX, couplings=[("0", "2")], chip_id="chip")
    assert device.claims_for("0", "readout") == frozenset({Claim("module:read_out:R21B")})
    assert distance(device, "0", "2") == 1.0
    unmapped = device_from_backend(backend, QID_TO_MUX)
    claims = unmapped.op_claims(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY).ops[0])
    assert Claim(CHIP_SCOPE, mode="exclusive:step:CheckFreq@0") in claims


def test_plan_from_qdash_task_calls_keeps_ids_params_and_directed_pairs():
    calls = [
        WorkerTaskCall(name="CheckFreq", call_id="coarse", run={"detuning": 0.5}),
        SdkTaskCall(name="CheckFreq", call_id="fine", run={"detuning": 0.01}),
    ]
    plan = plan_from_calls(["0", "1"], calls, REGISTRY, step_id="ramsey", backend=FakeBackend())
    coarse, fine = plan.ops[0], plan.ops[1]
    assert (coarse.call_id, fine.call_id) == ("coarse", "fine")
    assert coarse.run_params["detuning"]["value"] == 0.5
    assert fine.run_params == {"detuning": 0.01}
    assert fine.after == {coarse.op_id}
    assert coarse.mode == "qubit"
    assert not coarse.fusable
    pairs = plan_from_calls(
        ["0-1", "3-2"], [TaskCall("CheckCR")], REGISTRY, backend=FakeBackend(), is_two_qubit=True
    )
    assert [op.sites for op in pairs.ops] == [("0-1",), ("3-2",)]
    assert pairs.ops[1].qubits == ("3", "2")
    assert pairs.ops[0].mode == "cr"
    with pytest.raises(ValueError, match="not a coupling"):
        plan_from_calls(["0"], [TaskCall("CheckCR")], REGISTRY, is_two_qubit=True)
    with pytest.raises(ValueError, match="qubit task, targets are couplings"):
        plan_from_calls(["0-1"], [TaskCall("CheckFreq")], REGISTRY, is_two_qubit=True)
    with pytest.raises(ValueError, match="repeat"):
        plan_from_calls(["0-1", "0-1"], [TaskCall("CheckCR")], REGISTRY, is_two_qubit=True)


def test_an_output_expands_to_every_name_it_publishes():
    spec = task_spec_from_base_task(Publishing)
    assert spec.writes == (FREQ, CW)
    coupling = task_spec_from_base_task(PublishingCR)
    # A control-role output publishes each name on the coupling, where V1 stores it.
    assert coupling.writes == ("cr_amplitude", "control_shift", "drive_shift")
