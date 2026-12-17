"""A Qibolab platform converts into a WiringIR that the generic scheduler plugins plan from.

The platform double has the attribute layout of Qibolab 0.2, so the test needs neither
Qibolab nor the QDash server: the schedulers come from ``qdash.plugin_sdk`` alone.
"""

from __future__ import annotations

from types import SimpleNamespace

from isolation import loaded_modules

from qdash.plugin_sdk import (
    OneQubitScheduleInput,
    ResourceConflictOneQubitScheduler,
    ResourceConflictTwoQubitScheduler,
    TwoQubitScheduleInput,
)
from qdash_qibocal_emulator.backend.wiring import platform_to_wiring_ir


def _qubit(drive: str, probe: str, acquisition: str, flux: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        drive=drive, drive_extra={}, flux=flux, probe=probe, acquisition=acquisition
    )


def _platform() -> SimpleNamespace:
    """Qubits 0 and 1 share readout line A; qubits 2 and 3 have their own lines.

    Qubit 3's drive channel is wired to the same controller port as qubit 2's. Qubits
    0 and 1 sit on controller ``ctrl0``; 2, 3 and 4 on ``ctrl1``.
    """
    ctrl0 = SimpleNamespace(
        channels={
            "0/drive": SimpleNamespace(path="1", lo="lo0"),
            "1/drive": SimpleNamespace(path="2", lo="lo0"),
            "lineA/probe": SimpleNamespace(path="9"),
            "lineA/acquisition": SimpleNamespace(path="10", probe="lineA/probe", twpa_pump="pA"),
        }
    )
    ctrl1 = SimpleNamespace(
        channels={
            "2/drive": SimpleNamespace(path="3"),
            "3/drive": SimpleNamespace(path="3"),
            "4/drive": SimpleNamespace(path="4"),
            "lineB/probe": SimpleNamespace(path="11"),
            "lineB/acquisition": SimpleNamespace(path="12", probe="lineB/probe"),
            "lineC/probe": SimpleNamespace(path="13"),
            "lineC/acquisition": SimpleNamespace(path="14", probe="lineC/probe"),
            "lineD/probe": SimpleNamespace(path="15"),
            "lineD/acquisition": SimpleNamespace(path="16", probe="lineD/probe"),
        }
    )
    return SimpleNamespace(
        qubits={
            0: _qubit("0/drive", "lineA/probe", "lineA/acquisition"),
            1: _qubit("1/drive", "lineA/probe", "lineA/acquisition"),
            2: _qubit("2/drive", "lineB/probe", "lineB/acquisition"),
            3: _qubit("3/drive", "lineC/probe", "lineC/acquisition"),
            4: _qubit("4/drive", "lineD/probe", "lineD/acquisition"),
        },
        instruments={"ctrl0": ctrl0, "ctrl1": ctrl1, "twpa": SimpleNamespace()},
    )


def test_shared_readout_lines_and_controller_ports_conflict() -> None:
    wiring = platform_to_wiring_ir(_platform())

    assert set(wiring.qubit_resources) == {"0", "1", "2", "3", "4"}
    assert wiring.qubits_conflict("0", "1")
    assert wiring.qubits_conflict("2", "3")
    assert not wiring.qubits_conflict("0", "2")
    assert not wiring.qubits_conflict("2", "4")
    assert "port:ctrl1/3" in wiring.qubit_resources["2"]
    assert {"controller:ctrl0", "lo:lo0", "twpa:pA"} <= wiring.qubit_tags["0"]
    assert wiring.metadata["source_format"] == "qibolab-platform"


def test_exclusive_controllers_serialize_their_qubits() -> None:
    wiring = platform_to_wiring_ir(_platform(), controller_exclusive=True)

    assert wiring.qubits_conflict("2", "4")
    assert not wiring.qubits_conflict("0", "4")


def test_qids_limit_the_described_qubits() -> None:
    wiring = platform_to_wiring_ir(_platform(), qids=["0", "4"])

    assert set(wiring.qubit_resources) == {"0", "4"}


def test_channels_without_a_controller_still_claim_their_id() -> None:
    platform = SimpleNamespace(
        qubits={"a": _qubit("shared", "pa", "aa"), "b": _qubit("shared", "pb", "ab")}
    )

    wiring = platform_to_wiring_ir(platform)

    assert wiring.qubit_resources["a"] == {"channel:shared", "channel:pa", "channel:aa"}
    assert wiring.qubits_conflict("a", "b")


def _two_drives(device_a: str, device_b: str) -> SimpleNamespace:
    """Qubits a and b on one controller, driven through port 1 of the given devices."""
    controller = SimpleNamespace(
        channels={
            "a/drive": SimpleNamespace(device=device_a, path="1"),
            "b/drive": SimpleNamespace(device=device_b, path="1"),
        }
    )
    return SimpleNamespace(
        qubits={
            "a": SimpleNamespace(drive="a/drive"),
            "b": SimpleNamespace(drive="b/drive"),
        },
        instruments={"ctrl": controller},
    )


def test_same_device_port_conflicts() -> None:
    wiring = platform_to_wiring_ir(_two_drives("device-a", "device-a"))

    assert "port:ctrl/device-a/1" in wiring.qubit_resources["a"]
    assert wiring.qubits_conflict("a", "b")


def test_same_port_number_on_different_devices_does_not_conflict() -> None:
    wiring = platform_to_wiring_ir(_two_drives("device-a", "device-b"), controller_exclusive=False)

    assert not wiring.qubits_conflict("a", "b")


def test_one_qubit_plan_separates_conflicting_qubits_and_parallelizes_the_rest() -> None:
    wiring = platform_to_wiring_ir(_platform())
    request = OneQubitScheduleInput(
        chip_id="emulator", qids=("0", "1", "2", "3", "4"), wiring=wiring
    )

    plan = ResourceConflictOneQubitScheduler().plan(request)

    assert plan.rounds == (("0", "2", "4"), ("1", "3"))


def test_two_qubit_plan_separates_conflicting_pairs_and_parallelizes_the_rest() -> None:
    wiring = platform_to_wiring_ir(_platform())
    # 0-2 and 1-4 meet on readout line A; 0-2 and 3-4 meet on qubit 2's and 3's port.
    request = TwoQubitScheduleInput(
        chip_id="emulator", pairs=("0-2", "1-4", "3-4", "1-3"), wiring=wiring
    )

    plan = ResourceConflictTwoQubitScheduler().plan(request)

    round_of = {pair: index for index, round_ in enumerate(plan.rounds) for pair in round_}
    assert round_of["0-2"] != round_of["1-4"]
    assert round_of["0-2"] != round_of["3-4"]
    assert round_of["1-4"] != round_of["3-4"]
    assert sorted(pair for round_ in plan.rounds for pair in round_) == sorted(request.pairs)
    parallel = ResourceConflictTwoQubitScheduler().plan(
        TwoQubitScheduleInput(chip_id="emulator", pairs=("0-4", "2-1"), wiring=None)
    )
    assert parallel.rounds == (("0-4", "2-1"),)


def test_wiring_module_imports_only_the_plugin_sdk_from_qdash() -> None:
    modules = loaded_modules("import qdash_qibocal_emulator.backend.wiring")

    qdash_modules = {name for name in modules if name == "qdash" or name.startswith("qdash.")}
    assert {name for name in qdash_modules if not name.startswith("qdash.plugin_sdk")} == {"qdash"}
    assert not {name.split(".")[0] for name in modules} & {"qibo", "qibolab", "qibocal"}
